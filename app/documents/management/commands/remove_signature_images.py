"""Dry-run (default) or remove the e-mail signature pictures stored as Documents.

    python manage.py remove_signature_images                       # the list and its digest
    python manage.py remove_signature_images --apply --actor UPN --expect-sha256 DIGEST

`--actor` names who asked for the cleanup (recorded as the remover); an
operator action on that person's instruction, so a READER account is accepted.
`--apply` removes exactly the reviewed list: the digest of the dry run's ids
must match, so a list that changed in between (a new message, a different rule)
stops before anything is written. Each removal is `remove_signature_image` — the
same soft removal as «Eemalda», on open and closed Teemad, nothing destroyed.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from app.core.errors import DomainError
from app.documents.services import remove_signature_image
from app.documents.signature_scan import signature_images


class Command(BaseCommand):
    help = "Dry-run (default) or remove the e-mail signature pictures stored as Documents."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Write; without it, a dry run.")
        parser.add_argument("--actor", default="", help="With --apply: the user (UPN) recorded.")
        parser.add_argument("--expect-sha256", default="", help="With --apply: the digest.")
        parser.add_argument("--show-rows", action="store_true", help="One line per file.")

    def handle(self, *args: Any, **options: Any) -> None:
        found = list(signature_images())
        digest = hashlib.sha256(
            "\n".join(sorted(str(item.document.pk) for item in found)).encode()
        ).hexdigest()
        teemad = Counter(item.matter_reference for item in found)
        closed = sum(1 for item in found if not item.matter_open)
        drawn = sum(1 for item in found if item.drawn_by_body)
        self.stdout.write(f"allkirjapilte                {len(found)}")
        self.stdout.write(f"teemasid                     {len(teemad)}")
        self.stdout.write(f"suletud teemadel             {closed}")
        self.stdout.write(f"kirja sisu joonistab (cid)   {drawn}")
        largest = max((item.version.size_bytes for item in found), default=0)
        self.stdout.write(f"suurim (baiti)               {largest}")
        self.stdout.write(f"nimekirja sha256             {digest}")
        if options["show_rows"]:
            for item in found:
                self.stdout.write(
                    f"  {item.document.pk} {item.matter_reference} "
                    f"{'avatud' if item.matter_open else 'suletud'} {item.version.size_bytes} "
                    f"{'cid' if item.drawn_by_body else 'nimi'} {item.version.original_filename}"
                )
        if not options["apply"]:
            self.stdout.write("PROOVIJOOKS, midagi ei muudetud")
            return
        if options["expect_sha256"] != digest:
            raise CommandError("--expect-sha256 ei vasta nimekirjale; vaata proovijooks üle.")
        actor = _requested_by(options["actor"])
        removed = 0
        with transaction.atomic():
            for item in found:
                try:
                    remove_signature_image(document=item.document, actor=actor)
                except DomainError as error:
                    raise CommandError(f"{item.document.pk}: {error}") from error
                removed += 1
        self.stdout.write(f"eemaldatud                   {removed}")


def _requested_by(identifier: str) -> Any:
    users = get_user_model()
    name = (identifier or "").strip()
    actor = users._default_manager.filter(**{users.USERNAME_FIELD: name}).first() if name else None
    if actor is None or not actor.is_active:
        raise CommandError("--actor: aktiivset kasutajat ei leitud.")
    return actor

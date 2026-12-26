"""Dry-run (default) or queue the files that became readable on 9.12.2026.

    python manage.py queue_newly_readable_files                       # the list and its digest
    python manage.py queue_newly_readable_files --apply --expect-sha256 DIGEST

Signed containers (`.asice`/`.bdoc`, `app.documents.extraction.asic`, KO
9.12.2026) and Word 97-2003 documents (`.doc`, `app.documents.extraction.word97`)
were settled NOT_APPLICABLE while nothing could open them, so none of them is in
the reader's queue. DigiDoc containers (`.ddoc`, `app.documents.extraction.ddoc`)
joined them on 21.12.2026 (data audit, KO «Open and read these»), and files an
import stored untyped though their name says Word, Excel, PDF or another format
that is read (`containers.parsing_mime_type`) on 22.12.2026, and those whose bytes
say it where the name does not on 26.12.2026. `--apply` puts exactly the reviewed
list back to PENDING — the current version of a live Document, nothing else
changed — and the ordinary extraction worker does the rest: it reads each one; a
container's files become Documents under it, and are read in turn.
The digest of the dry run's version ids must match, so a list that changed in
between stops before anything is written.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import F

from app.documents.containers import (
    DDOC_MIME_TYPE,
    SIGNED_CONTAINER_MIME_TYPE,
    UNTYPED_MIME_TYPE,
    parsing_mime_type,
)
from app.documents.enums import ExtractionState
from app.documents.extraction import supported_mime_types
from app.documents.models import DocumentVersion

WORD97_MIME_TYPE = "application/msword"


def newly_readable() -> list[DocumentVersion]:
    readable = supported_mime_types()
    candidates = (
        DocumentVersion.objects.filter(
            mime_type__in=[
                SIGNED_CONTAINER_MIME_TYPE,
                DDOC_MIME_TYPE,
                WORD97_MIME_TYPE,
                UNTYPED_MIME_TYPE,
            ],
            extraction_state=ExtractionState.NOT_APPLICABLE,
            document__removed_at__isnull=True,
            document__current_version_id=F("pk"),
        )
        .select_related("document__matter")
        .order_by("pk")
    )
    # An untyped file whose name says nothing is opened here to learn what it is.
    return [
        version
        for version in candidates
        if version.mime_type != UNTYPED_MIME_TYPE or parsing_mime_type(version) in readable
    ]


class Command(BaseCommand):
    help = "Dry-run (default) or queue stored signed containers and .doc files for reading."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Write; without it, a dry run.")
        parser.add_argument("--expect-sha256", default="", help="With --apply: the digest.")

    def handle(self, *args: Any, **options: Any) -> None:
        found = newly_readable()
        digest = hashlib.sha256("\n".join(str(v.pk) for v in found).encode()).hexdigest()
        teemad = Counter(v.document.matter_id for v in found)
        closed = sum(1 for v in found if not v.document.matter.is_open)
        words = sum(1 for v in found if v.mime_type == WORD97_MIME_TYPE)
        untyped = sum(1 for v in found if v.mime_type == UNTYPED_MIME_TYPE)
        ddocs = sum(1 for v in found if v.mime_type == DDOC_MIME_TYPE)
        containers = sum(1 for v in found if parsing_mime_type(v) == SIGNED_CONTAINER_MIME_TYPE)
        self.stdout.write(f"faile                        {len(found)}")
        self.stdout.write(f"ümbrikke (.asice/.bdoc)      {containers}")
        self.stdout.write(f"DigiDoc-ümbrikke (.ddoc)     {ddocs}")
        self.stdout.write(f"Wordi 97-2003 (.doc)         {words}")
        self.stdout.write(f"teemasid                     {len(teemad)}")
        self.stdout.write(f"suletud teemadel             {closed}")
        self.stdout.write(f"tüübita (octet-stream)       {untyped}")
        self.stdout.write(f"nimekirja sha256             {digest}")
        if not options["apply"]:
            return
        if options["expect_sha256"] != digest:
            raise CommandError(
                "Nimekiri on muutunud või --expect-sha256 puudub; midagi ei kirjutatud."
            )
        with transaction.atomic():
            updated = DocumentVersion.objects.filter(
                pk__in=[v.pk for v in found], extraction_state=ExtractionState.NOT_APPLICABLE
            ).update(extraction_state=ExtractionState.PENDING, extraction_note="")
            if updated != len(found):
                raise CommandError(f"Muudetaks {updated} rida, oodati {len(found)}; tagasi võetud.")
        self.stdout.write(f"järjekorda pandud            {updated}")

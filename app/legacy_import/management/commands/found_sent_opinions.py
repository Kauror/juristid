"""Place sent opinions found outside the register on closed Teemad.

Some Teemad say an opinion went out, yet carry no sent letter: the copy was kept
in the legal department's OneNote or on its SharePoint site, not in Postipoiss.
After a person has matched each file to its Teema by hand, this command records
it the way an applied Postipoiss letter is recorded: the file as the Teema's
final opinion document and a sent `Submission` dated on the Teema's send date.

The list is a tab-separated manifest, one file per line:

    REF  SENT_ON  SOURCE  FILENAME  SHA256  ORIGINAL_NAME  WHERE  [KIND]

``KIND`` is optional and defaults to a formal opinion. An informal opinion (an
e-mail or a OneNote note, no signature or letterhead) is recorded as
``INFORMAL_WRITTEN_RESPONSE``; Koda's «no comments» answer as
``NO_OBJECTION_RESPONSE``.

``FILENAME`` is under ``--files``; its bytes must hash to ``SHA256``. Every line
is checked before anything is written, and a line that would not hold refuses
the whole run: a Teema that is a test Teema, a Teema that already has a sent
opinion within seven days of the date, or a file whose bytes differ. With
``--dry-run`` the real path runs and is rolled back, and the evidence bytes it
stored are removed again.
"""

from __future__ import annotations

import datetime
import hashlib
import mimetypes
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from app.core.errors import DomainError

SOURCE_PREFIX = "leitud-arvamus"
SOURCES = {"OneNote", "SharePoint", "Outlook", "koda.orgusaar.ee"}
KINDS = {
    "FORMAL_OPINION",
    "INFORMAL_WRITTEN_RESPONSE",
    "NO_OBJECTION_RESPONSE",
    "JOINT_LETTER",
    "KODA_PROPOSAL",
    "PARLIAMENTARY_SUBMISSION",
}
EXTRA_TYPES = {
    ".msg": "application/vnd.ms-outlook",
    ".asice": "application/vnd.etsi.asic-e+zip",
    ".bdoc": "application/vnd.etsi.asic-e+zip",
    ".ddoc": "application/x-ddoc",
}


def mime_for(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in EXTRA_TYPES:
        return EXTRA_TYPES[suffix]
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def read_manifest(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) not in (7, 8):
            raise CommandError(
                f"rida {number}: oodati 7 või 8 tabeldusmärgiga välja, leiti {len(parts)}"
            )
        ref, sent_on, source, filename, sha, original, where = (p.strip() for p in parts[:7])
        kind = parts[7].strip() if len(parts) == 8 and parts[7].strip() else "FORMAL_OPINION"
        if kind not in KINDS:
            raise CommandError(f"rida {number}: tundmatu liik {kind!r}")
        if source not in SOURCES:
            raise CommandError(f"rida {number}: tundmatu allikas {source!r}")
        try:
            day = datetime.date.fromisoformat(sent_on)
        except ValueError:
            raise CommandError(f"rida {number}: kuupäev {sent_on!r} ei ole AAAA-KK-PP") from None
        rows.append(
            {
                "ref": ref,
                "sent_on": day,
                "source": source,
                "filename": filename,
                "sha256": sha.lower(),
                "original": original or filename,
                "where": where,
                "kind": kind,
            }
        )
    return rows


def place(row: dict[str, Any], content: bytes, *, actor: Any) -> str:
    """Record one found file on its Teema. Returns the new submission's id."""
    from app.documents.enums import DocumentRole
    from app.documents.models import DocumentVersion
    from app.documents.services import add_evidence_version, create_document
    from app.legacy_import.postipoiss import _same_act, matter_by_reference
    from app.matters.locks import lock_matter_for_evidence_integrity
    from app.submissions.enums import SentAtPrecision, SubmissionKind, SubmissionStatus
    from app.submissions.models import Submission

    if hashlib.sha256(content).hexdigest() != row["sha256"]:
        raise DomainError(f"{row['ref']}: faili {row['filename']} sisu ei vasta kontrollsummale.")
    matter = lock_matter_for_evidence_integrity(matter_by_reference(actor, row["ref"]).pk)
    if _same_act(matter, row["sent_on"]) is not None:
        raise DomainError(f"{row['ref']}: teemal on selle kuupäeva lähedal juba saadetud arvamus.")
    if Submission.objects.filter(matter=matter, final_version__sha256=row["sha256"]).exists():
        # A «no comments» answer is not an opinion, so the date check above lets
        # it through; the same file already sent on this Teema is the repeat.
        raise DomainError(f"{row['ref']}: see fail on teemal juba saadetuna kirjas.")
    version = (
        DocumentVersion.objects.filter(document__matter=matter, sha256=row["sha256"])
        .order_by("version_number")
        .first()
    )
    title = Path(row["original"]).stem[:400] or matter.title[:400]
    if version is None:
        document = create_document(
            matter=matter,
            title=title,
            role=DocumentRole.KODA_SUBMISSION_FINAL,
            created_by=actor,
            provenance_note=f"{row['source']} · {row['where']}"[:500],
        )
        version = add_evidence_version(
            document=document,
            content=content,
            original_filename=row["original"],
            mime_type=mime_for(row["original"]),
            uploaded_by=actor,
            expected_sha256=row["sha256"],
            acquired_at=timezone.now(),
            source_identifier=f"{SOURCE_PREFIX}:{row['source']}:{row['sha256'][:16]}",
        )
    submission = Submission.objects.create(
        matter=matter,
        kind=SubmissionKind(row.get("kind", "FORMAL_OPINION")),
        title=title,
        status=SubmissionStatus.SENT,
        sent_at=timezone.make_aware(datetime.datetime.combine(row["sent_on"], datetime.time(0, 0))),
        sent_at_precision=SentAtPrecision.DATE,
        final_version=version,
        created_by=actor,
        channel=row["source"],
        notes=(
            f"Leitud allikast {row['source']} ja teemaga käsitsi kokku viidud.\n"
            f"Asukoht: {row['where']}\n"
            f"Kuupäev: teema saatmise kuupäev."
        ),
    )
    return str(submission.pk)


class Command(BaseCommand):
    help = "Place hand-matched sent opinions from OneNote, SharePoint, Outlook and more."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--manifest", required=True)
        parser.add_argument("--files", required=True)
        parser.add_argument("--actor", required=True)
        parser.add_argument("--expect", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        from app.documents.models import DocumentVersion
        from app.legacy_import.postipoiss import _discard_rehearsal_bytes

        if not settings.REAL_DATA_ALLOWED:
            raise CommandError("REAL_DATA_ALLOWED is off in this environment.")
        rows = read_manifest(Path(options["manifest"]))
        if options["expect"] is not None and len(rows) != options["expect"]:
            raise CommandError(f"Nimekirjas on {len(rows)} rida, oodati {options['expect']}.")
        actor = get_user_model().objects.filter(email__iexact=options["actor"]).first()
        if actor is None:
            raise CommandError(f"Kasutajat {options['actor']} ei ole.")
        files = Path(options["files"])
        started = timezone.now()
        placed: list[str] = []
        refused: list[str] = []
        written_keys: list[str] = []
        with transaction.atomic():
            sid = transaction.savepoint()
            for row in rows:
                path = files / row["filename"]
                if not path.is_file():
                    refused.append(f"{row['ref']}: faili {row['filename']} ei ole")
                    continue
                try:
                    with transaction.atomic():
                        place(row, path.read_bytes(), actor=actor)
                except DomainError as refusal:
                    refused.append(str(refusal))
                    continue
                placed.append(row["ref"])
            if options["dry_run"] or refused:
                written_keys = list(
                    DocumentVersion.objects.filter(
                        source_identifier__startswith=f"{SOURCE_PREFIX}:", created_at__gte=started
                    ).values_list("storage_key", flat=True)
                )
                transaction.savepoint_rollback(sid)
            else:
                transaction.savepoint_commit(sid)
        if written_keys:
            _discard_rehearsal_bytes(written_keys)
        prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
        lines = [
            f"nimekirjas: {len(rows)}",
            f"väljasaadetud arvamusi lisatud: {len(placed)}",
            f"keeldutud: {len(refused)}",
        ] + [f"  {line}" for line in refused]
        self.stdout.write(prefix + "\n".join(lines))
        if refused and not options["dry_run"]:
            raise CommandError("Midagi ei salvestatud: nimekirjas on keeldutud ridu.")

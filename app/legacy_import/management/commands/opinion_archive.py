"""What the opinion archive holds, and whether its records agree.

    manage.py opinion_archive status
    manage.py opinion_archive verify

Both only read. The phases that loaded the archive were deleted on the owner's
word (docs/adr/0019, amendment 2026-12-27; its code is at commit ddcfb8bf7890).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Count what the opinion archive holds, or check that its records agree."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("phase", choices=["status", "verify"])

    def handle(self, *args: Any, **options: Any) -> None:
        if options["phase"] == "status":
            return self._status()
        return self._verify()

    def _status(self) -> None:
        from app.legacy_import.opinion_archive import (
            OpinionArchiveItem,
            OpinionArchiveMetadata,
            OpinionMatchCandidate,
            OpinionSubmissionImport,
        )
        from app.legacy_import.opinion_binary import OpinionArchiveMatterLink
        from app.legacy_import.opinion_enums import (
            HUMAN_DECIDED_STATES,
            OpinionCandidateState,
        )

        # Three disjoint numbers that together account for every candidate:
        # what nobody has decided, what the load filed, and what a person
        # answered. Printing only "ülevaatust ootel" made a finished row and a
        # rejected one indistinguishable from a queue nobody had started.
        rows = [
            ("arhiivikirjeid", OpinionArchiveItem.objects.count()),
            ("erinevaid baite", OpinionArchiveItem.objects.values("sha256").distinct().count()),
            ("tuletatud metaandmeid", OpinionArchiveMetadata.objects.count()),
            ("sidumiskandidaate", OpinionMatchCandidate.objects.count()),
            (
                "ülevaatust ootel",
                OpinionMatchCandidate.objects.filter(state=OpinionCandidateState.PENDING).count(),
            ),
            (
                "rakendatud",
                OpinionMatchCandidate.objects.filter(state=OpinionCandidateState.APPLIED).count(),
            ),
            (
                "ülevaataja otsustatud",
                OpinionMatchCandidate.objects.filter(state__in=HUMAN_DECIDED_STATES).count(),
            ),
            (
                "asendatud",
                OpinionMatchCandidate.objects.filter(
                    state=OpinionCandidateState.SUPERSEDED
                ).count(),
            ),
            ("teemaseoseid", OpinionArchiveMatterLink.objects.count()),
            ("arhiivist arvamusi", OpinionSubmissionImport.objects.count()),
            (
                "neist siin loodud",
                OpinionSubmissionImport.objects.filter(created_submission=True).count(),
            ),
        ]
        for label, value in rows:
            self.stdout.write(f"  {label:<24} {value:>8,}")

    def _verify(self) -> None:
        """Check what the import claims against what the database holds."""
        from django.db import models
        from django.db.models import Count

        from app.legacy_import.opinion_archive import (
            OpinionArchiveItem,
            OpinionMatchCandidate,
            OpinionSubmissionImport,
        )
        from app.legacy_import.opinion_enums import OpinionCandidateState
        from app.submissions.enums import SentAtPrecision, SubmissionStatus

        problems: list[str] = []

        duplicated = (
            OpinionArchiveItem.objects.values("archive_sha256", "archive_relative_path")
            .annotate(n=Count("pk"))
            .filter(n__gt=1)
            .count()
        )
        if duplicated:
            problems.append(f"{duplicated} arhiivikirjet on kataloogitud rohkem kui korra")

        mismatched = 0
        for record in OpinionSubmissionImport.objects.select_related("item", "document_version"):
            version = record.document_version
            if version is not None and version.sha256 != record.item.sha256:
                mismatched += 1
        if mismatched:
            problems.append(f"{mismatched} arvamusel erineb tõendi SHA-256 arhiivi omast")

        # A historical Submission whose date came from the register must say so.
        # A DATE-precision row rendered as a timestamp is the defect this field
        # exists to prevent.
        wrong_precision = OpinionSubmissionImport.objects.filter(
            created_submission=True,
            submission__sent_at_precision=SentAtPrecision.TIMESTAMP,
        ).count()
        if wrong_precision:
            problems.append(
                f"{wrong_precision} taastatud arvamust väidab kellaaja täpsust, "
                "mida allikas ei andnud"
            )

        unevidenced = OpinionSubmissionImport.objects.filter(
            submission__status=SubmissionStatus.SENT, submission__final_version__isnull=True
        ).count()
        if unevidenced:
            problems.append(f"{unevidenced} saadetud arvamust ilma lõpliku tõendita")

        # The provenance chain has to describe one decision end to end: this
        # file → this candidate → this Matter → this Submission. A row that
        # names candidate A while its Submission sits on candidate A's *other*
        # Matter is not a small inconsistency, it is an explanation that would
        # mislead the next person who trusts it (brief 46; this task, 19).
        crossed_item = (
            OpinionSubmissionImport.objects.filter(candidate__isnull=False)
            .exclude(candidate__item_id=models.F("item_id"))
            .count()
        )
        if crossed_item:
            problems.append(f"{crossed_item} arhiiviimpordil viitab kandidaat teisele failile")

        crossed_matter = (
            OpinionSubmissionImport.objects.filter(candidate__matter__isnull=False)
            .exclude(candidate__matter_id=models.F("submission__matter_id"))
            .count()
        )
        if crossed_matter:
            problems.append(f"{crossed_matter} arhiiviimpordil on kandidaadil teine teema")

        # APPLIED means "this produced a canonical Submission". A row claiming
        # it without an import naming it is a candidate that left the queue
        # without leaving a record — the failure mode the state exists to make
        # impossible.
        unbacked = (
            OpinionMatchCandidate.objects.filter(state=OpinionCandidateState.APPLIED)
            .filter(submission_imports__isnull=True)
            .count()
        )
        if unbacked:
            problems.append(f"{unbacked} rakendatud kandidaadil ei ole ühtegi arhiiviimporti")

        doubled = (
            OpinionSubmissionImport.objects.values("submission_id")
            .annotate(n=Count("pk"))
            .filter(n__gt=1)
            .count()
        )
        if doubled:
            self.stdout.write(
                f"  {doubled} arvamusel on mitu arhiivi esinemist — see on lubatud: "
                "sama kiri võib arhiivis olla mitu korda."
            )

        # Supersession and multi-Matter links are checked here rather than in
        # their own command, because an operator who runs one verify and reads
        # "all checks passed" has been told something about the whole import.
        from app.legacy_import.opinion_links import link_findings
        from app.legacy_import.opinion_supersede import superseded_findings

        problems.extend(superseded_findings())
        problems.extend(link_findings())

        if problems:
            for problem in problems:
                self.stdout.write(self.style.ERROR(f"  {problem}"))
            raise CommandError(f"{len(problems)} kontrolli viga.")
        self.stdout.write(self.style.SUCCESS("  kõik kontrollid läbitud"))

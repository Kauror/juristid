"""Load Postipoiss letters and apply the calibrated pairings (docs/adr/0216).

Phases, in this order:

* ``plan --package DIR`` — read and check everything, write nothing, print the
  manifest digest a reviewer approves.
* ``load --package DIR --expect-package-sha256 SHA`` — store the letters, files
  and proposals. Idempotent; decides nothing.
* ``auto-apply [--dry-run]`` — apply every pending pairing in the calibrated
  tier. ``--dry-run`` runs the real code and rolls back.
* ``accept-list --kirja-ids FILE --actor EMAIL [--dry-run]`` — accept the
  suggested Teema for each listed letter (one Kirja ID per line), as the named
  person would on the Postipoiss page: the owner round's reviewed batch
  (owner decision 9.12). ``--dry-run`` runs the real code and rolls back.
* ``complete-applied [--dry-run]`` — a letter applied earlier without a file
  whose file a later package brought becomes the opinion it is.
* ``attach-earlier [--dry-run]`` — tie opinions imported before 9.12 to the
  Lovable send the synchronisation ended a request with (owner decision 9.12).
* ``remove-list --kirja-ids FILE [--dry-run]`` — delete the listed letters,
  their files, archive bytes and search rows; the numbers stay in code so a
  later package does not bring them back (owner decision 9.12: letters that are
  not legal work; only numbers in `postipoiss_removed`). All or nothing;
  refuses a letter tied to a Teema.
* ``status`` — counts.

The letters are real Koda correspondence: the write phases need
``REAL_DATA_ALLOWED``, like the opinion archive.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Count

from app.core.errors import DomainError
from app.legacy_import import postipoiss
from app.legacy_import.postipoiss_models import PostipoissLetter, PostipoissPairing


class Command(BaseCommand):
    help = "Postipoisi kirjad: plan, load, auto-apply, status."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "phase",
            choices=[
                "plan",
                "load",
                "auto-apply",
                "accept-list",
                "complete-applied",
                "attach-earlier",
                "remove-list",
                "status",
            ],
        )
        parser.add_argument("--package", default="")
        parser.add_argument("--expect-package-sha256", default="")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--kirja-ids", default="")
        parser.add_argument("--actor", default="")

    def handle(self, *args: Any, **options: Any) -> None:
        phase = options["phase"]
        try:
            if phase == "status":
                self._status()
            elif phase == "plan":
                package = postipoiss.read_package(self._package(options))
                self.stdout.write(postipoiss.load(package, write=False).as_text())
            elif phase == "complete-applied":
                if not options["dry_run"]:
                    self._require_gate()
                completed = postipoiss.complete_applied(write=not options["dry_run"])
                prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + completed.as_text())
            elif phase == "attach-earlier":
                if not options["dry_run"]:
                    self._require_gate()
                attached = postipoiss.attach_earlier(write=not options["dry_run"])
                prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + attached.as_text())
            elif phase == "remove-list":
                if not options["dry_run"]:
                    self._require_gate()
                if not options["kirja_ids"]:
                    raise CommandError("remove-list vajab --kirja-ids FAIL.")
                with open(options["kirja_ids"], encoding="utf-8-sig") as handle:
                    ids = [line.strip() for line in handle if line.strip()]
                removed = postipoiss.remove_letters(ids, write=not options["dry_run"])
                prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + removed.as_text())
                if removed.refused or removed.not_listed:
                    raise CommandError(
                        "Midagi ei eemaldatud: nimekirjas on keeldutud või puuduvaid kirju."
                    )
            elif phase == "accept-list":
                if not options["dry_run"]:
                    self._require_gate()
                self._accept_list(options)
            elif phase == "load":
                self._require_gate()
                if not options["expect_package_sha256"]:
                    raise CommandError("load vajab --expect-package-sha256 (plan prindib selle).")
                package = postipoiss.read_package(
                    self._package(options), expected_sha256=options["expect_package_sha256"]
                )
                self.stdout.write(postipoiss.load(package, write=True).as_text())
            else:
                if not options["dry_run"]:
                    self._require_gate()
                report = postipoiss.auto_apply(write=not options["dry_run"])
                prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + report.as_text())
        except DomainError as error:
            raise CommandError(str(error)) from error

    def _accept_list(self, options: dict[str, Any]) -> None:
        from django.contrib.auth import get_user_model
        from django.db import transaction

        if not options["kirja_ids"] or not options["actor"]:
            raise CommandError("accept-list vajab --kirja-ids FAIL ja --actor E-POST.")
        actor = get_user_model().objects.filter(email__iexact=options["actor"]).first()
        if actor is None:
            raise CommandError(f"Kasutajat {options['actor']} ei ole.")
        with open(options["kirja_ids"], encoding="utf-8-sig") as handle:
            ids = [line.strip() for line in handle if line.strip()]
        from django.utils import timezone

        from app.documents.models import DocumentVersion

        started = timezone.now()
        written_keys: list[str] = []
        counts = {"accepted": 0, "created": 0, "joined": 0, "linked": 0}
        skipped: list[str] = []
        with transaction.atomic():
            sid = transaction.savepoint()
            for kirja_id in ids:
                pairing = PostipoissPairing.objects.filter(letter__kirja_id=kirja_id).first()
                if pairing is None:
                    skipped.append(f"{kirja_id}: kirja ei ole")
                    continue
                try:
                    with transaction.atomic():
                        outcome = postipoiss.accept(pairing, actor=actor)
                except DomainError as refusal:
                    skipped.append(f"{kirja_id}: {refusal}")
                    continue
                counts["accepted"] += 1
                counts["created"] += int(outcome.submission_created)
                counts["joined"] += int(outcome.joined_existing)
                counts["linked"] += int(outcome.answer_linked)
            if options["dry_run"]:
                written_keys = list(
                    DocumentVersion.objects.filter(
                        source_identifier__startswith=f"{postipoiss.SOURCE_PREFIX}:",
                        created_at__gte=started,
                    ).values_list("storage_key", flat=True)
                )
                transaction.savepoint_rollback(sid)
            else:
                transaction.savepoint_commit(sid)
        if written_keys:
            # The evidence bytes are outside the transaction (QA26-BUG-07).
            postipoiss._discard_rehearsal_bytes(written_keys)
        lines = [
            f"kinnitatud: {counts['accepted']}",
            f"uusi väljasaadetud arvamusi: {counts['created']}",
            f"liidetud olemasoleva arvamusega: {counts['joined']}",
            f"seotud Lovable'i saatmise või vastatud tähtajaga: {counts['linked']}",
            f"vahele jäetud: {len(skipped)}",
        ] + [f"  {line}" for line in skipped]
        prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
        self.stdout.write(prefix + "\n".join(lines))

    def _package(self, options: dict[str, Any]) -> str:
        if not options["package"]:
            raise CommandError("--package on kohustuslik.")
        return str(options["package"])

    def _require_gate(self) -> None:
        if not settings.REAL_DATA_ALLOWED:
            raise CommandError(
                "REAL_DATA_ALLOWED is off in this environment. Postipoiss letters are real "
                "Koda correspondence and may only be loaded where the deployment says so."
            )

    def _status(self) -> None:
        from app.legacy_import.postipoiss_removed import REMOVED_KIRJA_IDS

        self.stdout.write(f"kirju: {PostipoissLetter.objects.count()}")
        still = PostipoissLetter.objects.filter(kirja_id__in=REMOVED_KIRJA_IDS).count()
        self.stdout.write(
            f"eemaldamiseks märgitud kirju: {len(REMOVED_KIRJA_IDS)}, neist veel alles {still}"
        )
        for row in (
            PostipoissPairing.objects.values("state", "tier")
            .annotate(n=Count("id"))
            .order_by("state", "tier")
        ):
            self.stdout.write(f"  {row['state']:<10} {row['tier']}  {row['n']}")

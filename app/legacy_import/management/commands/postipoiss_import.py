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
* ``choose-list --pairs FILE --actor EMAIL [--dry-run]`` — put each listed
  letter on the named Teema (one ``KIRJA_ID;aaaa_nr`` per line), as the named
  person would with «Vali teema»: the files review of 10.12 (owner decision
  10.12). Waiting and background letters only. All or nothing.
* ``background-list --kirja-ids FILE --actor EMAIL --note TEXT [--dry-run]`` —
  leave each listed waiting letter as background with the note, as the named
  person would with «Jäta taustaks». All or nothing.
* ``complete-applied [--dry-run]`` — a letter applied earlier without a file
  whose file a later package brought becomes the opinion it is.
* ``attach-earlier [--dry-run]`` — tie opinions imported before 9.12 to the
  Lovable send the synchronisation ended a request with (owner decision 9.12).
* ``remove-list --kirja-ids FILE [--dry-run]`` — delete the listed letters,
  their files, archive bytes and search rows; the numbers stay in code so a
  later package does not bring them back (owner decision 9.12: letters that are
  not legal work; only numbers in `postipoiss_removed`). All or nothing;
  refuses a letter tied to a Teema.
* ``corrections [--corrections FILE] [--dry-run]`` — put right the rows the
  host's corrections file lists (`postipoiss_corrections`; default
  ``POSTIPOISS_CORRECTIONS_FILE``): a row typed over with another letter's
  facts, letters carrying another letter's file. All or nothing; bytes stay.
  ``plan``/``load`` read the same file, so a package cannot undo them.
* ``read-letters [--limit N] [--pause SECONDS] [--dry-run]`` — read the files of
  letters whose bytes nobody has read yet, with the document parser in its
  isolated container, and keep the text in paragraphs (`letter_reading`; owner
  decision 20.12). One file at a time, ``--pause`` between files (default 1 s);
  ``--dry-run`` only counts what is waiting.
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
from app.legacy_import.postipoiss_corrections import load_corrections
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
                "choose-list",
                "background-list",
                "complete-applied",
                "attach-earlier",
                "remove-list",
                "corrections",
                "read-letters",
                "status",
            ],
        )
        parser.add_argument("--package", default="")
        parser.add_argument("--expect-package-sha256", default="")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--kirja-ids", default="")
        parser.add_argument("--actor", default="")
        parser.add_argument("--pairs", default="")
        parser.add_argument("--note", default="")
        parser.add_argument("--corrections", default="")
        parser.add_argument("--limit", type=int, default=0)
        parser.add_argument("--pause", type=float, default=1.0)

    def handle(self, *args: Any, **options: Any) -> None:
        phase = options["phase"]
        try:
            if phase == "status":
                self._status()
            elif phase == "plan":
                package = postipoiss.read_package(self._package(options))
                self.stdout.write(
                    postipoiss.load(
                        package,
                        write=False,
                        corrections=load_corrections(options["corrections"] or None),
                    ).as_text()
                )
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
            elif phase == "corrections":
                if not options["dry_run"]:
                    self._require_gate()
                corrections = load_corrections(options["corrections"] or None)
                if not corrections.source:
                    raise CommandError(
                        "corrections vajab --corrections FAIL või POSTIPOISS_CORRECTIONS_FILE."
                    )
                corrected = postipoiss.apply_corrections(
                    write=not options["dry_run"], corrections=corrections
                )
                prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + corrected.as_text())
                if corrected.refused and not options["dry_run"]:
                    raise CommandError("Midagi ei salvestatud: mõni parandus keelduti.")
            elif phase == "read-letters":
                from app.legacy_import.letter_reading import read_letters

                if not options["dry_run"]:
                    self._require_gate()
                if options["pause"] < 0:
                    raise CommandError("--pause ei saa olla negatiivne.")
                read = read_letters(
                    write=not options["dry_run"],
                    limit=options["limit"] or None,
                    pause_seconds=options["pause"],
                )
                prefix = "PROOVIJOOKS, midagi ei loetud\n" if options["dry_run"] else ""
                self.stdout.write(prefix + read.as_text())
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
            elif phase in ("choose-list", "background-list"):
                if not options["dry_run"]:
                    self._require_gate()
                self._decide_list(phase, options)
            elif phase == "load":
                self._require_gate()
                if not options["expect_package_sha256"]:
                    raise CommandError("load vajab --expect-package-sha256 (plan prindib selle).")
                package = postipoiss.read_package(
                    self._package(options), expected_sha256=options["expect_package_sha256"]
                )
                self.stdout.write(
                    postipoiss.load(
                        package,
                        write=True,
                        corrections=load_corrections(options["corrections"] or None),
                    ).as_text()
                )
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

    def _decide_list(self, phase: str, options: dict[str, Any]) -> None:
        """`choose-list` / `background-list`: a reviewed list, decided as one act.

        Unlike `accept-list`, a refusal stops the whole list: these rows were
        checked one by one, so a letter that no longer fits means the list is
        stale, and nothing of it is written.
        """
        from django.contrib.auth import get_user_model
        from django.db import transaction
        from django.db.models import Q
        from django.utils import timezone

        from app.documents.models import DocumentVersion

        given = options["actor"] or "-"
        actor = (
            get_user_model().objects.filter(Q(upn__iexact=given) | Q(email__iexact=given)).first()
        )
        if actor is None:
            raise CommandError(f"{phase} vajab --actor E-POST (olemasolev kasutaja).")
        if phase == "choose-list":
            if not options["pairs"]:
                raise CommandError("choose-list vajab --pairs FAIL (KIRJA_ID;aaaa_nr real).")
            rows = _list_rows(options["pairs"], pairs=True)
        else:
            if not options["kirja_ids"] or not options["note"].strip():
                raise CommandError("background-list vajab --kirja-ids FAIL ja --note TEKST.")
            rows = [(kirja_id, "") for kirja_id, _ in _list_rows(options["kirja_ids"], pairs=False)]
        started = timezone.now()
        written_keys: list[str] = []
        counts = {"decided": 0, "created": 0, "joined": 0, "linked": 0}
        refused: list[str] = []
        with transaction.atomic():
            sid = transaction.savepoint()
            for kirja_id, reference in rows:
                pairing = PostipoissPairing.objects.filter(letter__kirja_id=kirja_id).first()
                if pairing is None:
                    refused.append(f"{kirja_id}: kirja ei ole")
                    continue
                try:
                    with transaction.atomic():
                        if phase == "choose-list":
                            outcome = postipoiss.choose(pairing, actor=actor, reference=reference)
                            counts["created"] += int(outcome.submission_created)
                            counts["joined"] += int(outcome.joined_existing)
                            counts["linked"] += int(outcome.answer_linked)
                        else:
                            postipoiss.leave_as_background(
                                pairing, actor=actor, note=options["note"].strip()
                            )
                except DomainError as refusal:
                    refused.append(f"{kirja_id}: {refusal}")
                    continue
                counts["decided"] += 1
            rollback = options["dry_run"] or bool(refused)
            if rollback:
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
            f"nimekirjas: {len(rows)}",
            f"otsustatud: {counts['decided']}",
            f"uusi väljasaadetud arvamusi: {counts['created']}",
            f"liidetud olemasoleva arvamusega: {counts['joined']}",
            f"seotud Lovable'i saatmise või vastatud tähtajaga: {counts['linked']}",
            f"keeldutud: {len(refused)}",
        ] + [f"  {line}" for line in refused]
        prefix = "PROOVIJOOKS, midagi ei salvestatud\n" if options["dry_run"] else ""
        self.stdout.write(prefix + "\n".join(lines))
        if refused and not options["dry_run"]:
            raise CommandError("Midagi ei salvestatud: nimekirjas on keeldutud kirju.")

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


def _list_rows(path: str, *, pairs: bool) -> list[tuple[str, str]]:
    """One letter per line; with ``pairs``, ``KIRJA_ID;aaaa_nr``. Blank lines and
    ``#`` comments are skipped; a repeated letter is refused (one decision each)."""
    rows: list[tuple[str, str]] = []
    with open(path, encoding="utf-8-sig") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if pairs:
                kirja_id, sep, reference = line.rpartition(";")
                if not sep or not kirja_id.strip() or not reference.strip():
                    raise CommandError(f"Rida pole kujul KIRJA_ID;aaaa_nr: {line!r}")
                rows.append((kirja_id.strip(), reference.strip()))
            else:
                rows.append((line, ""))
    seen = [kirja_id for kirja_id, _ in rows]
    if len(seen) != len(set(seen)):
        raise CommandError("Nimekirjas on sama kiri mitu korda.")
    return rows

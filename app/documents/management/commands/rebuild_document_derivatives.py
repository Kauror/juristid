"""Build derived content again from the originals, then drop what it replaced.

This command is the proof that derivatives are disposable. It re-extracts the
selected versions and the result should be indistinguishable from the first
time. A test asserts exactly that (Stage-2B brief 47, 68).

**The order is extract, then delete.** It used to be the other way around, and
that was a hole in the one guarantee the rest of this subsystem is built to
keep. Deleting first means the window between the delete and a successful parse
is a window in which the file has no searchable text at all — and a parser
regression, a missing OCR language, a full disk, or a `--all` run against a
corpus one bad commit later turns that window into a permanent state for
however many files the run reached. Everything else here already refuses that
order: `_write_derivative` builds the new representation before demoting the
old, and `_record_failure` deliberately leaves an existing ACTIVE derivative
alone. So does this now. A version whose rebuild did not reach DONE keeps
exactly what it had, and is named in the summary. When the file reader itself
is unavailable the run stops at once and the version it was on gets back the
state it had, so a rebuild never turns the archive into a reading queue.

What it does **not** touch: `DocumentVersion`, its bytes, its checksum, or the
`EmailAttachmentLink` rows recording which message an attachment arrived in.
Those are evidence and provenance; only the parser's opinions are rebuilt.

Scope is required. There is no bare form that rebuilds the whole archive,
because a command whose default is "reprocess everything" is one typo away from
an afternoon of OCR (Stage-2B brief 48).

**`--kind` is a narrower tool with its own rules** (`app.documents.rereading`): the files
one reader read before its current version, one transaction each. It can be stopped (Ctrl+C,
SIGTERM, `--minutes`, `--limit`) and started again, and a file it gets nothing new from is
left exactly as it was.
"""

from __future__ import annotations

import collections
import signal
import time
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from app.documents.rereading import KINDS

#: `--kind`: this many unexpected errors in a row are not about the files.
ERRORS_IN_A_ROW = 10


class Command(BaseCommand):
    help = "Delete and regenerate derived content for the selected document versions."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--matter", help="Matter reference, e.g. 2026_42.")
        parser.add_argument("--document", help="Document UUID.")
        # Not `--version`: every Django management command already has one, and
        # argparse raises at parse time rather than at definition time, so the
        # collision only appeared when somebody ran the command. It did.
        parser.add_argument("--version-id", dest="version_id", help="DocumentVersion UUID.")
        parser.add_argument(
            "--all",
            action="store_true",
            help="Every version in the database. Required to be explicit; there is no default.",
        )
        parser.add_argument(
            "--kind",
            action="append",
            choices=KINDS,
            help="Only files read by an earlier version of this reader; may be repeated. "
            "The whole archive unless narrowed. What was read already is not read again.",
        )
        parser.add_argument("--limit", type=int, default=0, help="With --kind: at most N files.")
        parser.add_argument(
            "--minutes", type=float, default=0, help="With --kind: start no file after this."
        )
        parser.add_argument(
            "--pause", type=float, default=0, help="With --kind: seconds to rest after each file."
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be rebuilt and change nothing.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from app.documents.enums import ExtractionState
        from app.documents.extraction.orchestrator import (
            PARSER_UNAVAILABLE,
            claim_version,
            discard_inactive_derivatives,
            extract_document_version,
        )
        from app.documents.models import DocumentVersion
        from app.matters.models import Matter

        versions = DocumentVersion.objects.select_related("document", "document__matter")
        selectors = 0

        if options["version_id"]:
            versions = versions.filter(pk=options["version_id"])
            selectors += 1
        if options["document"]:
            versions = versions.filter(document_id=options["document"])
            selectors += 1
        if options["matter"]:
            parsed = Matter.parse_reference(options["matter"])
            if parsed is None:
                raise CommandError(f"{options['matter']!r} is not a Matter reference.")
            year, number = parsed
            versions = versions.filter(
                document__matter__reference_year=year,
                document__matter__reference_number=number,
            )
            selectors += 1
        if options["all"]:
            selectors += 1

        if options["kind"]:
            self._reread(versions, sorted(set(options["kind"])), options)
            return
        if options["limit"] or options["minutes"] or options["pause"]:
            raise CommandError("--limit, --minutes and --pause need --kind.")

        if selectors == 0:
            raise CommandError(
                "Choose what to rebuild: --version-id, --document, --matter, --kind or --all."
            )

        total = versions.count()
        if options["dry_run"]:
            self.stdout.write(f"Ehitaks uuesti {total} versiooni tuletised. Midagi ei muudetud.")
            return

        rebuilt = 0
        kept = 0
        states: dict[str, int] = {}
        for pk in versions.values_list("pk", flat=True).iterator():
            # Read now rather than when the list was made: a long run would
            # otherwise put back a state the row has since left.
            before = (
                DocumentVersion.objects.filter(pk=pk)
                .values("extraction_state", "extraction_note", "extraction_attempts")
                .first()
            )
            claimed = claim_version(pk, force=True)
            if before is None or claimed is None:  # pragma: no cover - deleted or locked
                continue
            report = extract_document_version(claimed)
            if report.state == PARSER_UNAVAILABLE:
                # Not a verdict on this file, and the next one would hear the
                # same. The claim was handed back as PENDING; the file was not
                # waiting before, so it gets back what it said before the claim.
                if before["extraction_state"] != ExtractionState.PROCESSING:
                    DocumentVersion.objects.filter(
                        pk=pk,
                        extraction_state=ExtractionState.PENDING,
                        extraction_claimed_at__isnull=True,
                    ).update(**before, updated_at=timezone.now())
                raise CommandError(
                    f"The file reader is not available; stopped after {rebuilt} rebuilt and "
                    f"{kept} kept of {total}. The remaining versions were not touched."
                )
            states[report.state] = states.get(report.state, 0) + 1
            if report.state == ExtractionState.DONE:
                # The new representation is live; the one it replaced, and the
                # failure rows of any earlier attempt, are now safe to remove.
                discard_inactive_derivatives(claimed)
                rebuilt += 1
            else:
                # Nothing was promoted, so nothing is dropped. The previous
                # representation is still what search reads — degraded, and
                # recoverable by fixing whatever failed and running again.
                kept += 1

        summary = ", ".join(f"{state}: {count}" for state, count in sorted(states.items()))
        self.stdout.write(self.style.SUCCESS(f"Uuesti ehitatud {rebuilt} versiooni. {summary}"))
        if kept:
            # Said out loud. A rebuild that quietly left a tenth of the corpus
            # on the previous parser's output reads as a clean run otherwise.
            self.stdout.write(
                self.style.WARNING(
                    f"{kept} versiooni ei jõudnud valmis; neil jäi kehtima varasem "
                    "tuletis. Otsing töötab, kuid sisu on vana."
                )
            )

    def _reread(self, versions: Any, kinds: list[str], options: dict[str, Any]) -> None:
        """`--kind`: counts only, never a file's name or words."""
        from app.documents import rereading

        for kind in kinds:
            read = rereading.read_by([kind], versions).count()
            waiting = rereading.outdated([kind], versions).count()
            self.stdout.write(f"{kind}: {read} files, {waiting} to read again")
            if kind == "msg":
                bare = rereading.without_a_body(versions)
                self.stdout.write(f"msg: {bare} of them have no stored body to compare")
        if options["dry_run"]:
            self.stdout.write("Nothing was changed.")
            return

        chosen = list(
            rereading.outdated(kinds, versions).order_by("?").values_list("pk", flat=True)
        )
        stop: list[str] = []
        handlers = {
            number: signal.signal(number, lambda *_: stop.append("asked to stop"))
            for number in (signal.SIGTERM, signal.SIGINT)
        }
        began = time.monotonic()
        counts: collections.Counter[str] = collections.Counter()
        listings = files = pictures = 0
        errors = 0
        why = "all read"
        try:
            for at, pk in enumerate(chosen):
                if stop:
                    why = stop[0]
                    break
                if options["limit"] and at >= options["limit"]:
                    why = "limit"
                    break
                if options["minutes"] and time.monotonic() - began >= options["minutes"] * 60:
                    why = "time"
                    break
                try:
                    one = rereading.reread(pk, kinds)
                except Exception as error:  # by type only: a message may quote a file
                    counts[f"error {type(error).__name__}, old text kept"] += 1
                    errors += 1
                    if errors >= ERRORS_IN_A_ROW:
                        why = f"{errors} errors in a row"
                        break
                    continue
                errors = 0
                if one.reader_unavailable:
                    why = "the file reader is not available"
                    break
                counts[one.outcome] += 1
                listings += one.listings
                files += one.files
                pictures += one.pictures
                if (at + 1) % 100 == 0:
                    self.stdout.write(f"{at + 1}/{len(chosen)}, {time.monotonic() - began:.0f} s")
                    self.stdout.flush()
                if options["pause"]:
                    time.sleep(options["pause"])
        finally:
            for number, handler in handlers.items():
                signal.signal(number, handler)
            summary = ", ".join(f"{name}: {n}" for name, n in sorted(counts.items())) or "none"
            self.stdout.write(f"Read again: {summary}")
            self.stdout.write(f"Opinion listings kept up with their text: {listings}")
            if "msg" in kinds:
                self.stdout.write(
                    f"Found inside messages and not added: {files} files, "
                    f"{pictures} pictures (signatures too)"
                )
        left = rereading.outdated(kinds, versions).count()
        self.stdout.write(f"Stopped: {why}. Still on an earlier reader: {left}")
        if why == "the file reader is not available" or errors >= ERRORS_IN_A_ROW:
            raise CommandError(f"Stopped early: {why}. The rest was not touched.")

"""Store OneNote page texts on their Teemad, without files, or take one run back
(`app.legacy_import.onenote_page_texts`, docs/adr/0205 amendment of 2026-12-31).

    python manage.py onenote_page_texts import --package P --expect-pages N --expect-links N
    python manage.py onenote_page_texts undo   --batch ID  --expect-pages N --expect-links N

Both read only and print counts until ``--apply`` is given. ``--apply`` also needs
``--operator-intent`` (``onenote-page-texts-import`` / ``onenote-page-texts-undo``), a
backup set taken and verified to level 2 shortly before (``--backup-set``, mounted at
``LOVABLE_SYNC_BACKUP_DIR``), ``JURISTID_ONENOTE_CAPTURE_IMPORT`` and
``REAL_DATA_ALLOWED``; the import also ``--expect-manifest-sha256`` and ``--label``.

The import writes every page and link or none, and a second run writes nothing. Stdout
carries counts only; ``--out`` writes the full report, which names Teemad: keep it and
the package outside the repository.
"""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser

from app.legacy_import import onenote_page_texts as page_texts
from app.legacy_import.onenote_capture import CaptureError


class Command(BaseCommand):
    help = "Store OneNote page texts on their Teemad without files, or undo one run."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("mode", choices=["import", "undo"])
        parser.add_argument("--package", default="", help="import: the sealed package directory.")
        parser.add_argument("--batch", default="", help="undo: the batch id the import printed.")
        parser.add_argument("--expect-pages", type=int, required=True)
        parser.add_argument("--expect-links", type=int, required=True)
        parser.add_argument("--apply", action="store_true", help="Write. Without it: read only.")
        parser.add_argument("--operator-intent", default="")
        parser.add_argument("--expect-manifest-sha256", default="")
        parser.add_argument("--backup-set", default="")
        parser.add_argument("--label", default="", help="import --apply: a name for this run.")
        parser.add_argument("--out", default="", help="Write the full JSON report here.")

    def handle(self, *args: Any, **options: Any) -> None:
        # `docker stop` sends SIGTERM: leave through the same path as Ctrl-C.
        def _terminate(signum: int, frame: Any) -> None:
            raise SystemExit(128 + signum)

        previous = signal.signal(signal.SIGTERM, _terminate)
        try:
            if options["mode"] == "import":
                self._import(options)
            else:
                self._undo(options)
        except CaptureError as error:
            raise CommandError(str(error)) from error
        except ValidationError as error:
            raise CommandError("--batch is not a batch id") from error
        finally:
            signal.signal(signal.SIGTERM, previous)

    def _import(self, options: dict[str, Any]) -> None:
        if not options["package"]:
            raise CommandError("import: give --package.")
        if options["apply"] and not options["label"].strip():
            raise CommandError("import --apply: name the run with --label.")
        plan = page_texts.build_plan(page_texts.load_package(Path(options["package"])))
        report: dict[str, Any] = {**plan.summary(), "applied": False}
        self._write_out(options, {**report, "problem_list": plan.problems})
        if options["apply"]:
            result = page_texts.apply(
                plan,
                expect_pages=options["expect_pages"],
                expect_links=options["expect_links"],
                operator_intent=options["operator_intent"],
                expect_manifest_sha256=options["expect_manifest_sha256"],
                backup_set=options["backup_set"],
                label=options["label"].strip(),
            )
            report = {**report, **result, "applied": not result["nothing_to_write"]}
            self._write_out(options, report)
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not options["apply"]:
            self._judge(options, plan.package.counts, plan.problems)

    def _undo(self, options: dict[str, Any]) -> None:
        if not options["batch"]:
            raise CommandError("undo: give --batch.")
        plan = page_texts.build_undo(options["batch"])
        report: dict[str, Any] = {**plan.summary(), "applied": False}
        if options["apply"]:
            result = page_texts.undo(
                options["batch"],
                expect_pages=options["expect_pages"],
                expect_links=options["expect_links"],
                operator_intent=options["operator_intent"],
                backup_set=options["backup_set"],
            )
            report = {**report, **result, "applied": bool(result["links_removed"])}
        self._write_out(options, {**report, "problem_list": plan.problems})
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not options["apply"]:
            self._judge(options, plan.counts, plan.problems)

    def _judge(self, options: dict[str, Any], counts: dict[str, int], problems: list[str]) -> None:
        """A dry run ends in an error when the same run with ``--apply`` would refuse."""
        page_texts._refuse_counts("Found", counts, options["expect_pages"], options["expect_links"])
        if problems:
            raise CommandError(f"{len(problems)} problem(s); --out lists them")

    def _write_out(self, options: dict[str, Any], report: dict[str, Any]) -> None:
        if options["out"]:
            Path(options["out"]).write_text(
                json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
            )

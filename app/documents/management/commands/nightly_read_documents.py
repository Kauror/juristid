"""The nightly cycle's ``documents`` step: read the files added since last night.

`manage.py nightly_read_documents --outcome-json`

Until now a file uploaded to a Teema, or brought in by an import, stayed PENDING until
somebody ran `run_extraction_worker` by hand (docs/adr/0072), so it was missing from search
and from what ChatGPT could read. The backlog was read once on 9.12.2026 (5,502 files) and
nothing has read the new ones since. This step reads them every night, **bounded**:

* at most ``--limit`` files a night (default `settings.NIGHTLY_DOCUMENTS_LIMIT`, 400);
* it starts no new file once less than `MARGIN_SECONDS` remain before the step's soft
  deadline (``JURISTID_STEP_DEADLINE``, set by `app.core.nightly_bounded`), so a night with a
  large import finishes the rest on the following nights instead of running into the hard
  budget;
* a file gets `FIRST_SECONDS` at its first try. One that needs longer (a long scan) is put
  back, marked in its note, and never gets the short try again. It waits behind every other
  file and is read with the full limit (``DOCUMENT_PARSER_BATCH_WALL_SECONDS``) on a night
  when that much time is left before the soft deadline. Once one has waited `WAITED_LONG`,
  the longest waiting goes first, one a night. Only the full limit running out makes it
  FAILED;
* one file at a time, the smallest first, through the worker's own claim and publish
  (`extraction.orchestrator`): one bad file ends FAILED and the step goes on; a killed step
  loses nothing (its claim goes stale and is taken again).

The files with no Teema («Failid teemata», docs/adr/0289) are read after them, with what is
left of the same limit and the same deadline, and only on a night the Teemad's own queue
ends empty. They are in the same counts. Each gets `FIRST_SECONDS`; one that needs more ends
FAILED here, and is read with the full limit once it is tied to a Teema, or by
`manage.py loose_files --read --again`.

The 2026-09-10 incident that demoted the worker (a 16,000-file drain saturating a USB array)
does not repeat here: the database is on the NVMe disk since 4.12, the 9.12 drain of 5,502
files showed no slow fsync, and a night reads hundreds at most.

A file the parsers cannot read (a scan, a damaged file) is the file's state, not the step's
failure: it is counted as ``failed_files``. The step itself is FAILED only when the file reader
is unavailable (``PARSER_UNAVAILABLE``: the file goes back to the queue untouched and the step
stops) or something unexpected stops the loop. ``--dry-run`` counts the queue and reads nothing.
``--outcome-json`` ends with one machine line for `app.core.nightly_outcome`; no file name or
content is ever in it.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Case, Q, When
from django.utils import timezone

logger = logging.getLogger(__name__)

OUTCOME_PREFIX = "OUTCOME-JSON "
OK = "ok"
FAILED = "failed"
#: No new file is started with less than this left before the soft deadline: one large file
#: (a 200-page PDF, a container with annexes) takes a minute or two.
MARGIN_SECONDS = 180.0
#: What a file gets at its first try: a scan of about fifty pages (docs/adr/0230 §Limits). A
#: few longer ones no longer take the night from every other new file.
FIRST_SECONDS = 300.0
#: A file put back this long ago goes before the new ones, at most one a night.
WAITED_LONG = dt.timedelta(days=7)
STEP_DEADLINE_ENV = "JURISTID_STEP_DEADLINE"  # = app.core.nightly_bounded.STEP_DEADLINE_ENV

#: Why the loop stopped.
EMPTY = "empty"
LIMIT = "limit"
DEADLINE = "deadline"
PARSER = "parser_unavailable"
ERROR = "error"


def _deadline() -> float | None:
    """The step's soft deadline as a wall-clock epoch, or None outside the nightly cycle.

    Unreadable is spent, never unbounded (as `app.register_watch.sources.http`)."""
    raw = os.environ.get(STEP_DEADLINE_ENV, "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return 0.0


def run(*, limit: int, dry_run: bool = False) -> dict[str, Any]:
    from app.documents.enums import ExtractionState
    from app.documents.extraction.orchestrator import (
        CLAIM_LOST,
        PARSER_UNAVAILABLE,
        PUT_BACK,
        PUT_BACK_MARK,
        claim_version,
        extract_document_version,
        pending_versions,
        put_back_note,
        was_put_back,
    )
    from app.documents.loose_files import waiting_to_be_read

    def left() -> int:
        return int(pending_versions().count() + waiting_to_be_read().count())

    counts: dict[str, Any] = {
        "dry_run": dry_run,
        "read": 0,
        "done": 0,
        "not_applicable": 0,
        "failed_files": 0,
        "put_back": 0,
        "pending_before": left(),
    }
    stopped = EMPTY
    if dry_run:
        counts.update(pending_left=counts["pending_before"], stopped=stopped, status=OK)
        return counts

    deadline = _deadline()
    # A row another reader holds, or lost mid-read, is not ours tonight. Without
    # this, `pending_versions()` can hand the same row back on every pass and a
    # run with no deadline (by hand) would never end.
    skipped: set[Any] = set()
    full = float(settings.DOCUMENT_PARSER_BATCH_WALL_SECONDS)
    put_back = Q(extraction_note__startswith=PUT_BACK_MARK)
    # The one that goes first tonight, if any has waited that long.
    overdue = (
        pending_versions()
        .filter(put_back, extraction_note__lt=put_back_note(timezone.now() - WAITED_LONG))
        .order_by("extraction_note")
        .first()
    )
    no_time = False
    counts["skipped"] = 0
    try:
        while True:
            if limit and counts["read"] >= limit:
                stopped = LIMIT
                break
            if deadline is not None and time.time() > deadline - MARGIN_SECONDS:
                stopped = DEADLINE
                break
            # The smallest first: a few long scans take a whole night between them,
            # and every other new file would wait behind them to become searchable.
            # Those put back come after all of them, but for the one overdue.
            candidate, overdue = overdue, None
            if candidate is None:
                candidate = (
                    pending_versions()
                    .exclude(pk__in=skipped)
                    .order_by(Case(When(put_back, then=1), default=0), "size_bytes", "created_at")
                    .first()
                )
            if candidate is None:
                stopped = DEADLINE if no_time else EMPTY
                break
            whole = was_put_back(candidate)
            if whole and deadline is not None and time.time() + full > deadline:
                # Needs a night with more time left; the short try has already failed.
                skipped.add(candidate.pk)
                no_time = True
                continue
            claimed = claim_version(candidate.pk)
            if claimed is None:  # another reader took it between the read and the claim
                skipped.add(candidate.pk)
                counts["skipped"] += 1
                continue
            report = extract_document_version(
                claimed, first_seconds=None if whole else FIRST_SECONDS
            )
            if report.state == PARSER_UNAVAILABLE:
                stopped = PARSER
                break
            if report.state == CLAIM_LOST:
                skipped.add(candidate.pk)
                counts["skipped"] += 1
                continue
            if report.state == PUT_BACK:
                counts["put_back"] += 1
                continue
            counts["read"] += 1
            if report.state == ExtractionState.DONE:
                counts["done"] += 1
            elif report.state == ExtractionState.NOT_APPLICABLE:
                counts["not_applicable"] += 1
            else:
                counts["failed_files"] += 1
        if stopped == EMPTY:
            stopped = _read_loose_files(counts, limit=limit, deadline=deadline)
    except Exception as exc:  # by type only, never a message: it may quote a file
        logger.error("nightly documents: stopped by %s", type(exc).__name__)
        stopped = ERROR
    counts["pending_left"] = left()
    counts["stopped"] = stopped
    counts["status"] = FAILED if stopped in (PARSER, ERROR) else OK
    return counts


def _read_loose_files(counts: dict[str, Any], *, limit: int, deadline: float | None) -> str:
    """Read the files with no Teema until the night's limit or time is out; why it stopped."""
    from app.documents.enums import ExtractionState
    from app.documents.extraction.isolation import ParserUnavailable
    from app.documents.loose_files import read_file, waiting_to_be_read

    while True:
        if limit and counts["read"] >= limit:
            return LIMIT
        if deadline is not None and time.time() > deadline - MARGIN_SECONDS:
            return DEADLINE
        file = waiting_to_be_read().defer("body").first()
        if file is None:
            return EMPTY
        try:
            state = read_file(file, wall_seconds=FIRST_SECONDS)
        except ParserUnavailable:
            return PARSER
        counts["read"] += 1
        if state == ExtractionState.DONE:
            counts["done"] += 1
        elif state == ExtractionState.NOT_APPLICABLE:
            counts["not_applicable"] += 1
        else:
            counts["failed_files"] += 1


class Command(BaseCommand):
    help = "Read the files added since the last night into search (bounded, nightly)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="At most this many files (default: settings.NIGHTLY_DOCUMENTS_LIMIT).",
        )
        parser.add_argument("--dry-run", action="store_true", help="Count the queue, read nothing.")
        parser.add_argument(
            "--outcome-json",
            action="store_true",
            help="end with one OUTCOME-JSON line for the nightly cycle",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        limit = options["limit"]
        if limit is None:
            limit = int(getattr(settings, "NIGHTLY_DOCUMENTS_LIMIT", 400))
        counts = run(limit=max(0, limit), dry_run=options["dry_run"])
        if options["dry_run"]:
            self.stdout.write(
                f"Would read up to {limit} of {counts['pending_before']} waiting file(s)."
            )
        else:
            self.stdout.write(
                f"Read {counts['read']} file(s): {counts['done']} done, "
                f"{counts['not_applicable']} not applicable, {counts['failed_files']} unreadable; "
                f"{counts['pending_left']} left ({counts['stopped']})."
            )
        if counts["status"] != OK:
            self.stderr.write(f"FAILED: {counts['stopped']}")
        if options["outcome_json"]:
            self.stdout.write(OUTCOME_PREFIX + json.dumps(counts, sort_keys=True))
        if counts["status"] != OK:
            raise SystemExit(1)

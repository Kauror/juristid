"""How document processing is doing, from the rows and marks that already exist (r98, ADR 0239).

Counts and ages only — never a file name, a path or a document's words. Mutually exclusive
states are kept apart and never summed into one «problems» figure:

* waiting (PENDING), being processed (PROCESSING; a claim older than the stale window is shown
  as interrupted, not as running), read (DONE), failed (FAILED, split by the recorded reason),
  not processed on purpose (NOT_APPLICABLE; a signed ASiC-E container is *intentional*, not a
  failure), and read once while a Teema was created (INTAKE_READ, no persistent extraction).

What the schema does not record is said, not guessed: there is no per-file processing time
(so no duration is shown), and a failure's *category* is read from the note the isolation layer
wrote («kestis üle», «mälu», «ootamatult»), not from a stored code. The reader's mark says its
loop is turning; the parser services' reachability is checked from this process only when it can
reach their sockets, and says «ei kontrollitud» otherwise. Nothing is reprocessed.
"""

from __future__ import annotations

import datetime as dt
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.db.models import Count, Min, OuterRef, Q, Subquery
from django.utils import timezone

from app.documents.enums import DerivativeStatus, ExtractionState
from app.documents.extraction import heartbeat
from app.documents.models import Document, DocumentDerivative, DocumentVersion
from app.documents.preview import NO_TEXT_CODES, OCR_UNAVAILABLE_CODES, corpus_worker_running
from app.documents.uploads import SIGNED_CONTAINER_MIME_TYPE

#: The reasons the isolation layer writes beside a FAILED file, by a fragment of the sentence.
FAILURE_KINDS: tuple[tuple[str, str], ...] = (
    ("kestis üle", "timeout"),
    ("protsessoriaega", "cpu_limit"),
    ("mälu", "memory_limit"),
    ("ajutine fail ületas", "file_limit"),
    ("tulemus ületas", "output_limit"),
    ("ootamatult", "crashed"),
    ("vastus oli vigane", "protocol"),
)
KIND_LABELS = {
    "timeout": "Ajapiir",
    "cpu_limit": "Protsessoriaja piir",
    "memory_limit": "Mälupiir",
    "file_limit": "Ajutise faili piir",
    "output_limit": "Tulemuse mahupiir",
    "crashed": "Lugeja lõpetas ootamatult",
    "protocol": "Vigane vastus",
    "other": "Muu põhjus",
}


def failure_kind(note: str) -> str:
    for fragment, kind in FAILURE_KINDS:
        if fragment in note:
            return kind
    return "other"


@dataclass
class ServiceMark:
    label: str
    state: str  # "ok" | "stale" | "unknown" | "not_service"
    line: str


@dataclass
class Health:
    counts: dict[str, int]
    failures: dict[str, int]
    interrupted: int
    oldest_waiting_age: dt.timedelta | None
    intentionally_unprocessed: int
    unsupported_other: int
    marks: list[ServiceMark] = field(default_factory=list)
    limits: list[str] = field(default_factory=list)
    #: FAILED files that held no text to read, and image files whose text needs
    #: a recognition engine that is not installed: kept apart from the reader's
    #: real failures (audit FUNB-06). Told by the failed derivative's code.
    no_text: int = 0
    ocr_unavailable: int = 0
    #: Whether a corpus worker's mark is fresh here. Not a deployed service since
    #: docs/adr/0072, so the waiting files are not being read (audit FUNB-05).
    worker_running: bool = False
    #: Current versions of live documents whose words are not in the search.
    not_in_search: int = 0

    @property
    def real_failures(self) -> int:
        """FAILED less the files that simply held no readable text."""
        return max(0, self.counts.get("FAILED", 0) - self.no_text - self.ocr_unavailable)


def _parser_socket(name: str) -> ServiceMark:
    configured = str(getattr(settings, name, "") or "")
    label = "Parser" if name == "DOCUMENT_PARSER_SOCKET" else name
    if not configured:
        return ServiceMark(label, "unknown", "Selles protsessis seadistamata; ei kontrollitud")
    if sys.platform == "win32":  # the parser sockets exist on the Linux host only
        return ServiceMark(label, "unknown", "Ei kontrollitud (pole Linuxi hostis)")
    path = Path(configured)
    if not path.exists():
        return ServiceMark(
            label, "unknown", "Pesa pole sellest protsessist nähtav; ei kontrollitud"
        )
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        probe.connect(configured)
    except OSError:
        return ServiceMark(label, "stale", "Pesa ei vasta")
    finally:
        probe.close()
    return ServiceMark(label, "ok", "Pesa vastab")


def real_failure_count() -> int:
    """`Health.real_failures` in one statement, for a page that needs only the number
    (Süsteemi seis; the /haldus/ query budget)."""
    newest_failure_code = (
        DocumentDerivative.objects.filter(version=OuterRef("pk"), status=DerivativeStatus.FAILED)
        .order_by("-built_at")
        .values("error_code")[:1]
    )
    return (
        DocumentVersion.objects.filter(extraction_state=ExtractionState.FAILED)
        .annotate(code=Subquery(newest_failure_code))
        # A FAILED version with no failed derivative row has code NULL and counts,
        # as in collect(); `NOT (NULL IN (...))` alone would drop it.
        .filter(Q(code__isnull=True) | ~Q(code__in=NO_TEXT_CODES | OCR_UNAVAILABLE_CODES))
        .count()
    )


def collect(now: dt.datetime | None = None) -> Health:
    now = now or timezone.now()
    states = {
        row["extraction_state"]: row["n"]
        for row in DocumentVersion.objects.values("extraction_state").annotate(n=Count("pk"))
    }
    counts = {state.value: states.get(state.value, 0) for state in ExtractionState}
    stale_after = dt.timedelta(minutes=int(getattr(settings, "EXTRACTION_STALE_CLAIM_MINUTES", 30)))
    processing = DocumentVersion.objects.filter(extraction_state=ExtractionState.PROCESSING)
    interrupted = processing.filter(extraction_claimed_at__lt=now - stale_after).count()
    failures: dict[str, int] = {}
    no_text = ocr_unavailable = 0
    newest_failure_code = (
        DocumentDerivative.objects.filter(version=OuterRef("pk"), status=DerivativeStatus.FAILED)
        .order_by("-built_at")
        .values("error_code")[:1]
    )
    for note, code in (
        DocumentVersion.objects.filter(extraction_state=ExtractionState.FAILED)
        .annotate(code=Subquery(newest_failure_code))
        .values_list("extraction_note", "code")
    ):
        if code in NO_TEXT_CODES:
            no_text += 1
            continue
        if code in OCR_UNAVAILABLE_CODES:
            ocr_unavailable += 1
            continue
        kind = failure_kind(note or "")
        failures[kind] = failures.get(kind, 0) + 1
    # A file taken off its Matter is not read (`pending_versions`), so it is not waiting.
    waiting = DocumentVersion.objects.filter(
        extraction_state=ExtractionState.PENDING, document__removed_at__isnull=True
    )
    waiting_now = waiting.aggregate(first=Min("created_at"), n=Count("pk"))
    oldest = waiting_now["first"]
    counts[ExtractionState.PENDING.value] = waiting_now["n"]
    not_applicable = DocumentVersion.objects.filter(extraction_state=ExtractionState.NOT_APPLICABLE)
    signed = not_applicable.filter(mime_type=SIGNED_CONTAINER_MIME_TYPE).count()
    reader = heartbeat.INTAKE_READER
    age = reader.age_seconds()
    if age is None:
        reader_mark = ServiceMark(
            "Teema loomise lugeja", "unknown", "Märget pole (pole selles konteineris)"
        )
    elif reader.is_alive():
        reader_mark = ServiceMark(
            "Teema loomise lugeja", "ok", f"Tsükkel käib (märge {int(age)} s tagasi)"
        )
    else:
        reader_mark = ServiceMark("Teema loomise lugeja", "stale", f"Märge on {int(age)} s vana")
    not_in_search = (
        Document.objects.live()
        .filter(current_version__isnull=False)
        .exclude(current_version__extraction_state=ExtractionState.DONE)
        .count()
    )
    return Health(
        no_text=no_text,
        ocr_unavailable=ocr_unavailable,
        worker_running=corpus_worker_running(),
        not_in_search=not_in_search,
        counts=counts,
        failures=failures,
        interrupted=interrupted,
        oldest_waiting_age=(now - oldest) if oldest else None,
        intentionally_unprocessed=signed,
        unsupported_other=not_applicable.count() - signed,
        marks=[reader_mark, _parser_socket("DOCUMENT_PARSER_SOCKET")],
        limits=[
            "Töötlemise kestust ei salvestata, seega kestuse arvu ei näidata "
            "(ADR 0230: skaneeritud faili 240 s piir ootab tegelikku mõõtmist).",
            "Rikke põhjus loetakse isolatsioonikihi märkusest, mitte salvestatud koodist; "
            "tekstita fail ja puuduv tekstituvastus loetakse salvestatud koodist.",
            "Ei käivita ega kordatöötle ühtegi dokumenti.",
        ],
    )

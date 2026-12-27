"""The background virus check: which files wait, what an answer does, who decides (ADR 0270).

**No save, upload or page waits for this.** The save path is unchanged and does
not know the check exists: the worker *finds* the versions stored since the
check was first switched on that have no answer yet. So a scanner that is slow,
updating, down or switched off delays nothing, and the files that came meanwhile
are found when it is back. Files stored before that moment are never examined
(owner, 23.12.2026).

**A finding locks the bytes, nothing else.** The document, its text and its place
on the Teema stay; the two routes that hand out the file refuse it until an
administrator decides (:func:`is_locked`). A file that could not be checked stays
usable and is shown to the administrator.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet, Subquery
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.errors import DomainError
from app.documents import scanner_backends
from app.documents.models import DocumentVersion
from app.documents.scan_models import (
    FileScan,
    FileScanDecision,
    FileScannerControl,
    FileScanState,
)
from app.documents.scanner_backends import ScanInterrupted, ScannerUnavailable, Verdict

logger = logging.getLogger(__name__)

CHUNK_BYTES = 64 * 1024
#: A file that makes the scanner break off this many times is «could not be checked».
MAX_ATTEMPTS = 3
#: Files examined in one turn of the worker, so the switch is read again soon.
TURN_FILES = 20
#: Switched on and nothing heard for this long: somebody has to look.
SILENT_AFTER = dt.timedelta(hours=2)
#: Switched on and a file still without an answer after this long: the check has stopped,
#: even if the scanner answers.
WAITED_TOO_LONG = dt.timedelta(hours=2)
#: The scanner's signatures are updated daily; older than this, updating has stopped.
SIGNATURES_STALE_AFTER = dt.timedelta(days=4)
#: A clean answer older than this is asked for again: the signatures of that day did not
#: know what today's do.
RECHECK_AFTER = dt.timedelta(days=30)
#: Clean files asked about again in one night, between these hours (local time).
RECHECK_FILES = 100
RECHECK_HOURS = range(1, 5)


# -- the switch ------------------------------------------------------------------------


def control() -> FileScannerControl:
    """The control row as it stands; an unsaved, switched-off one when there is none."""
    return FileScannerControl.objects.filter(pk=1).first() or FileScannerControl(pk=1)


def switch(*, on: bool, actor: Any) -> None:
    with transaction.atomic():
        row, _ = FileScannerControl.objects.select_for_update().get_or_create(pk=1)
        if row.enabled == on:
            return
        row.enabled = on
        # Kept through an off and on again: the files stored in between are caught up.
        if on:
            row.switched_on_at = timezone.now()
            row.started_at = row.started_at or row.switched_on_at
        row.save(update_fields=["enabled", "started_at", "switched_on_at"])
        record_security_event(
            event_type=SecurityEventType.FILE_SCANNER_SWITCHED,
            actor=actor,
            detail={"enabled": on},
        )


# -- the queue -------------------------------------------------------------------------


def waiting(started_at: dt.datetime) -> QuerySet[DocumentVersion]:
    """Versions stored since ``started_at`` whose content has no answer yet.

    Files whose scan broke off come after the ones never tried, so one bad file
    cannot stand in front of the rest.
    """
    scans = FileScan.objects.filter(sha256=OuterRef("sha256"))
    return (
        DocumentVersion.objects.filter(created_at__gte=started_at)
        .exclude(Exists(scans.exclude(state=FileScanState.WAITING)))
        .annotate(tried=Subquery(scans.values("attempts")[:1]))
        .order_by(F("tried").asc(nulls_first=True), "created_at")
    )


# -- one file --------------------------------------------------------------------------


class _Reader:
    """The stored object in chunks, hashed on the way: the answer is about these bytes."""

    def __init__(self, handle: Any) -> None:
        self._handle = handle
        self._digest = hashlib.sha256()

    def __iter__(self) -> Iterator[bytes]:
        while chunk := self._handle.read(CHUNK_BYTES):
            self._digest.update(chunk)
            yield chunk

    @property
    def sha256(self) -> str:
        return self._digest.hexdigest()


def _record(sha256: str, verdict: Verdict, engine: str) -> bool:
    """Write the answer, unless another process already did. Never over a finished one."""
    with transaction.atomic():
        row, _ = FileScan.objects.select_for_update().get_or_create(
            sha256=sha256, defaults={"state": FileScanState.WAITING}
        )
        if row.state != FileScanState.WAITING:
            return False
        row.state = verdict.state
        row.detail = verdict.detail
        row.engine = engine
        row.attempts += 1
        row.scanned_at = timezone.now()
        row.save()
    return True


def _broke_off(sha256: str, engine: str, *, final: bool = True) -> None:
    """Count one try that ended without an answer. Never over an answer another process wrote.

    ``final=False`` for the storage's own failure: the file goes behind the others and keeps
    waiting, however long the storage is away.
    """
    with transaction.atomic():
        row, _ = FileScan.objects.select_for_update().get_or_create(
            sha256=sha256, defaults={"state": FileScanState.WAITING}
        )
        if row.state != FileScanState.WAITING:
            return
        tried = row.attempts + 1
        if final and tried >= MAX_ATTEMPTS:
            _record(sha256, Verdict(FileScanState.UNCHECKED, "scan interrupted"), engine)
            return
        row.attempts = min(tried, MAX_ATTEMPTS - 1)
        row.save()


def _examine(version: DocumentVersion) -> Verdict:
    from app.documents.services import evidence_storage

    try:
        handle = evidence_storage().open(version.storage_key, "rb")
    except FileNotFoundError:
        if not evidence_storage().exists(""):
            raise  # the whole storage is away, not this file
        # `check_evidence_integrity` owns a missing object; here it is only unexamined.
        return Verdict(FileScanState.UNCHECKED, "stored file missing")
    with handle:
        reader = _Reader(handle)
        verdict = scanner_backends.backend().scan(reader)
    if verdict.state == FileScanState.CLEAN and reader.sha256 != version.sha256:
        return Verdict(FileScanState.UNCHECKED, "stored file differs from its checksum")
    return verdict


def scan_version(version: DocumentVersion, *, engine: str = "") -> str | None:
    """Examine one stored file. The state recorded, or ``None`` when it broke off.

    Whatever goes wrong with one file is counted against that file, so it goes behind the
    others and ends as «could not be checked». Only a scanner that is not there and a
    database that is not there are nobody's file's fault.
    """
    try:
        verdict = _examine(version)
    except (ScannerUnavailable, DatabaseError):
        raise
    except ScanInterrupted as error:
        logger.warning("virus check broke off version=%s: %s", version.pk, error)
        _broke_off(version.sha256, engine)
        return None
    except PermissionError:
        # This one file's own trouble, not the storage's.
        logger.exception("virus check failed version=%s", version.pk)
        _broke_off(version.sha256, engine)
        return None
    except OSError as error:
        logger.warning("virus check: storage failed version=%s: %s", version.pk, error)
        _broke_off(version.sha256, engine, final=False)
        return None
    except Exception:
        logger.exception("virus check failed version=%s", version.pk)
        _broke_off(version.sha256, engine)
        return None
    if _record(version.sha256, verdict, engine) and verdict.state == FileScanState.FOUND:
        # The version and the signature; never the file's name (`views._open_evidence`).
        logger.error("virus check: %s in version=%s", verdict.detail, version.pk)
    return str(verdict.state)


# -- a clean answer, asked for again ---------------------------------------------------


def _due_again(engine: str, now: dt.datetime) -> FileScan | None:
    """The clean answer to ask for again now, or None: by day, or when tonight's are done.

    ``updated_at`` is when the row was last asked about, so a file that cannot be read
    tonight goes behind the others and is tried once a night.
    """
    local = timezone.localtime(now)
    if local.hour not in RECHECK_HOURS:
        return None
    tonight = local.replace(hour=RECHECK_HOURS.start, minute=0, second=0, microsecond=0)
    asked = FileScan.objects.filter(created_at__lt=tonight, updated_at__gte=tonight)
    if asked.count() >= RECHECK_FILES:
        return None
    return (
        FileScan.objects.filter(
            Exists(_on_file()),
            state=FileScanState.CLEAN,
            scanned_at__lt=now - RECHECK_AFTER,
            updated_at__lt=tonight,
        )
        .exclude(engine=engine)  # the same signatures would say the same
        .order_by("updated_at")
        .first()
    )


def _ask_again(scan: FileScan, *, engine: str) -> str | None:
    """Examine a clean file once more. The file stays as it is until there is an answer.

    Only «clean» and «found» replace the old answer; a try that ended any other way leaves it.
    """
    version = DocumentVersion.objects.filter(
        sha256=scan.sha256, document__removed_at__isnull=True
    ).first()
    verdict = None
    try:
        verdict = _examine(version) if version is not None else None
    except (ScannerUnavailable, DatabaseError):
        raise
    except Exception as error:
        logger.warning("virus check: not repeated scan=%s (%s)", scan.pk, type(error).__name__)
    with transaction.atomic():
        row = FileScan.objects.select_for_update().get(pk=scan.pk)
        if row.state != FileScanState.CLEAN:
            return None
        if verdict is not None and verdict.state in (FileScanState.CLEAN, FileScanState.FOUND):
            row.state = verdict.state
            row.detail = verdict.detail
            row.engine = engine
            row.scanned_at = timezone.now()
        row.save()
    if row.state == FileScanState.FOUND:
        logger.error("virus check: %s in scan=%s, clean before", row.detail, row.pk)
    return str(row.state)


@dataclass(frozen=True)
class Turn:
    """What one turn of the worker did."""

    examined: int = 0
    found: int = 0
    unchecked: int = 0
    #: The scanner did not answer; everything waits as it was.
    unavailable: bool = False


def run_turn(*, limit: int = TURN_FILES) -> Turn:
    """Examine what waits, oldest first. Does nothing while the switch is off.

    With nothing waiting, at night, one old clean answer is asked for again; so a new file
    never waits for more than one of those.
    """
    row = control()
    if not row.enabled or row.started_at is None or not scanner_backends.configured():
        return Turn()
    try:
        engine = scanner_backends.backend().engine()
    except ScannerUnavailable as error:
        logger.warning("virus check: no scanner: %s", error)
        return Turn(unavailable=True)
    FileScannerControl.objects.filter(pk=1).update(
        last_answer_at=timezone.now(), engine=engine.name, signatures_at=engine.signatures_at
    )
    examined = found = unchecked = 0
    seen: set[str] = set()
    for version in waiting(row.started_at)[:limit]:
        if version.sha256 in seen:
            continue
        seen.add(version.sha256)
        if not control().enabled:
            break
        try:
            state = scan_version(version, engine=engine.name)
        except ScannerUnavailable as error:
            logger.warning("virus check: scanner gone: %s", error)
            return Turn(examined, found, unchecked, unavailable=True)
        examined += 1
        found += state == FileScanState.FOUND
        unchecked += state == FileScanState.UNCHECKED
    if not examined and (due := _due_again(engine.name, timezone.now())) is not None:
        try:
            found += _ask_again(due, engine=engine.name) == FileScanState.FOUND
        except ScannerUnavailable as error:
            logger.warning("virus check: scanner gone: %s", error)
            return Turn(unavailable=True)
        examined += 1
    return Turn(examined, found, unchecked)


# -- the lock --------------------------------------------------------------------------

_LOCKING = (FileScanDecision.NONE, FileScanDecision.KEPT)


#: What a reader is told instead of the bytes, on every page that serves them.
LOCKED_FILE = "Faili ei saa avada: viirusekontroll leidis sellest ohu. Haldur vaatab selle üle."


def _locked() -> QuerySet[FileScan]:
    return FileScan.objects.filter(state=FileScanState.FOUND, decision__in=_LOCKING)


def is_locked(version: DocumentVersion) -> bool:
    """Whether this file's bytes are held back. One indexed read; never asks the scanner."""
    return is_locked_content(version.sha256)


def is_locked_content(sha256: str) -> bool:
    """The same question for bytes that are not a document's: an archive letter, an original."""
    return _locked().filter(sha256=sha256).exists()


def locked_contents() -> frozenset[str]:
    """The SHA-256 of every content held back, for whoever copies files in bulk."""
    return frozenset(_locked().values_list("sha256", flat=True))


def locked_since(moment: dt.datetime) -> frozenset[str]:
    """Of those, the ones found or decided on after ``moment``."""
    later = Q(scanned_at__gte=moment) | Q(decided_at__gte=moment)
    return frozenset(_locked().filter(later).values_list("sha256", flat=True))


# -- the administrator -----------------------------------------------------------------


def _on_file() -> QuerySet[DocumentVersion]:
    return DocumentVersion.objects.filter(
        sha256=OuterRef("sha256"), document__removed_at__isnull=True
    )


def undecided(state: str) -> QuerySet[FileScan]:
    """Answers of this kind nobody has decided on, for files still on a Teema."""
    return FileScan.objects.filter(Exists(_on_file()), state=state, decision=FileScanDecision.NONE)


def decided_findings() -> QuerySet[FileScan]:
    return (
        FileScan.objects.filter(Exists(_on_file()), state=FileScanState.FOUND)
        .exclude(decision=FileScanDecision.NONE)
        .select_related("decided_by")
        .order_by("-decided_at")
    )


#: Which decisions each kind of answer takes. A finding's may be changed later.
DECISIONS = {
    FileScanState.FOUND: (FileScanDecision.ALLOWED, FileScanDecision.KEPT),
    FileScanState.UNCHECKED: (FileScanDecision.SEEN,),
}


def decide(scan: FileScan, *, decision: str, actor: Any, **request_facts: Any) -> None:
    with transaction.atomic():
        row = FileScan.objects.select_for_update().get(pk=scan.pk)
        if decision not in DECISIONS.get(FileScanState(row.state), ()):
            raise DomainError("Tundmatu otsus.")
        row.decision = decision
        row.decided_by = actor
        row.decided_at = timezone.now()
        row.save(update_fields=["decision", "decided_by", "decided_at", "updated_at"])
        record_security_event(
            event_type=SecurityEventType.FILE_SCAN_DECIDED,
            actor=actor,
            subject=row,
            detail={"sha256": row.sha256, "signature": row.detail, "decision": decision},
            **request_facts,
        )


@dataclass(frozen=True)
class Health:
    ok: bool
    #: Counts and ages for the operator (`production_status`), English like its neighbours.
    detail: str
    found: int = 0
    unchecked: int = 0
    #: The scanner is on and has not answered, or its signatures are old.
    silent: bool = False
    stale: bool = False
    #: A file has waited too long, whatever the scanner answers.
    stuck: bool = False


def _waited_too_long(row: FileScannerControl, now: dt.datetime) -> bool:
    before = now - WAITED_TOO_LONG
    if row.started_at is None or row.switched_on_at is None or row.switched_on_at > before:
        return False
    return waiting(row.started_at).filter(created_at__lt=before).exists()


def health(now: dt.datetime | None = None) -> Health:
    now = now or timezone.now()
    found = undecided(FileScanState.FOUND).count()
    unchecked = undecided(FileScanState.UNCHECKED).count()
    row = control()
    silent = stale = stuck = lost = False
    if row.enabled and scanner_backends.configured():
        # Nobody asked it while the check was off, so the silence begins at the switching on.
        since = [at for at in (row.last_answer_at, row.switched_on_at) if at]
        silent = not since or now - max(since) > SILENT_AFTER
        stale = row.signatures_at is not None and now - row.signatures_at > SIGNATURES_STALE_AFTER
        stuck = _waited_too_long(row, now)
        parts = []
    elif row.enabled:
        lost = True
        parts = ["switched on, but no scanner is configured"]
    else:
        parts = ["off"]
    if found:
        parts.append(f"{found} file(s) locked, waiting for a decision")
    if silent:
        parts.append("the scanner does not answer")
    if stuck:
        parts.append("files wait too long")
    if stale:
        parts.append("virus signatures are not updated")
    if unchecked:
        parts.append(f"{unchecked} could not be checked")
    return Health(
        ok=not (found or silent or stuck or stale or lost),
        detail="; ".join(parts),
        found=found,
        unchecked=unchecked,
        silent=silent,
        stale=stale,
        stuck=stuck,
    )

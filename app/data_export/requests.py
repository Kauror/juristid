"""Exports asked for on Haldus → Eksport: asked, made, downloaded, deleted (ADR 0268 §10).

The page only writes that somebody asked. The export itself runs in a container of
its own that `scripts/deploy/juristid-export.sh --requested` starts from cron, under
the locks and in the hours every export keeps to, so a page never waits for it.

The files stay in `DATA_EXPORT_ROOT` for :data:`KEPT` and then go. The database says
which folder may be there; :func:`tidy` removes every other one.
"""

from __future__ import annotations

import datetime as dt
import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.errors import DomainError
from app.data_export import making
from app.data_export.checks import HELD_FILES
from app.data_export.exporter import Export
from app.data_export.models import OPEN, ExportRequest, ExportState
from app.documents.file_scan import locked_since
from app.matters.models import Matter

logger = logging.getLogger(__name__)

KEPT = dt.timedelta(days=7)
#: The host ends an export after two hours. One still «running» well after that was
#: killed together with whatever would have said so.
LOST_AFTER = dt.timedelta(hours=2, minutes=30)
#: Exports start between 8 and 20. Nobody starting one for longer than a night means
#: the server's job is not there.
WAITED_TOO_LONG = dt.timedelta(hours=24)
FOLDERS = "juristid-eksport-*"


def root() -> Path | None:
    """Where the page's exports are, or None where they are not set up."""
    return Path(settings.DATA_EXPORT_ROOT) if settings.DATA_EXPORT_ROOT else None


# -- the administrator -----------------------------------------------------------------


def ask(*, actor: Any, reason: str, **request_facts: Any) -> ExportRequest | None:
    """Write the request down. None when one is already open."""
    reason = reason.strip()
    if not reason:
        raise DomainError("Põhjus on kohustuslik.")
    try:
        with transaction.atomic():
            item = ExportRequest.objects.create(
                requested_by=actor, reason=reason[:300], requested_at=timezone.now()
            )
            record_security_event(
                event_type=SecurityEventType.EXPORT_GENERATED,
                actor=actor,
                subject=item,
                detail={"export": "all_data", "reason": item.reason, "state": "requested"},
                **request_facts,
            )
    except IntegrityError:
        return None
    return item


def open_request() -> ExportRequest | None:
    return ExportRequest.objects.filter(state__in=OPEN).select_related("requested_by").first()


def ready() -> list[ExportRequest]:
    """What can be downloaded now, newest first."""
    return list(
        ExportRequest.objects.filter(
            state=ExportState.READY, expires_at__gt=timezone.now()
        ).select_related("requested_by")
    )


def last_failed() -> bool:
    newest = ExportRequest.objects.order_by("-requested_at").first()
    return newest is not None and newest.state == ExportState.FAILED


def outdated(item: ExportRequest) -> bool:
    """Whether the export holds what Juristid has since given up or locked.

    A Teema deleted for good after the export began, or a file the virus check has locked
    since. Nothing of such an export is handed out; a new one takes its place.
    """
    began = item.started_at or item.requested_at
    if Matter.all_objects.filter(created_at__lt=began, deleted_at__gte=began).exists():
        return True
    locked = locked_since(began)
    return any(
        apps.get_model(label)._base_manager.filter(sha256__in=locked, created_at__lt=began).exists()
        for _name, label in HELD_FILES
    )


def file_of(item: ExportRequest, name: str) -> Path | None:
    """The file behind a listed name. A name that is not in the list is no file."""
    folder = root()
    if (
        folder is None
        or item.state != ExportState.READY
        or item.expires_at is None
        or item.expires_at <= timezone.now()
        or item.part(name) is None
        or outdated(item)
    ):
        return None
    path = folder / item.folder / name
    return path if path.is_file() else None


def record_download(item: ExportRequest, name: str, *, actor: Any, **request_facts: Any) -> None:
    record_security_event(
        event_type=SecurityEventType.DATA_EXPORT_DOWNLOADED,
        actor=actor,
        subject=item,
        detail={"file": name},
        **request_facts,
    )


def delete(item: ExportRequest, *, actor: Any, **request_facts: Any) -> None:
    """The files, now. The row stays: it says who made what."""
    with transaction.atomic():
        row = ExportRequest.objects.select_for_update().get(pk=item.pk)
        if row.state != ExportState.READY:
            return
        _deleted(row, actor=actor, **request_facts)
    _remove_folder(row.folder)


def _deleted(row: ExportRequest, *, actor: Any = None, **request_facts: Any) -> None:
    row.state = ExportState.DELETED
    row.save(update_fields=["state", "updated_at"])
    record_security_event(
        event_type=SecurityEventType.DATA_EXPORT_DELETED,
        actor=actor,
        subject=row,
        detail={"by": "person" if actor else "age"},
        **request_facts,
    )


def _remove_folder(name: str) -> None:
    folder = root()
    if folder is None or not name:
        return
    try:
        shutil.rmtree(folder / name)
    except FileNotFoundError:
        pass
    except OSError:
        # `tidy` tries again every few minutes, and `health` says so meanwhile.
        logger.exception("export folder not deleted: %s", name)


# -- the server's job ------------------------------------------------------------------


def tidy(now: dt.datetime | None = None) -> None:
    """Delete what is past its days and what no finished export owns."""
    now = now or timezone.now()
    folder = root()
    # Listed before the database is asked: a folder that appears later is not judged here.
    found = sorted(path.name for path in folder.glob(FOLDERS)) if folder else []
    _close_running(now, started_before=now - LOST_AFTER)
    with transaction.atomic():
        old = ExportRequest.objects.select_for_update().filter(
            state=ExportState.READY, expires_at__lte=now
        )
        for row in old:
            _deleted(row)
    if ExportRequest.objects.filter(state=ExportState.RUNNING).exists():
        return
    kept = set(
        ExportRequest.objects.filter(state=ExportState.READY).values_list("folder", flat=True)
    )
    for name in found:
        if name not in kept:
            _remove_folder(name)


def due() -> bool:
    return ExportRequest.objects.filter(state=ExportState.PENDING).exists()


def _close_running(now: dt.datetime, *, started_before: dt.datetime | None = None) -> None:
    """Exports that ended without a word: closed here, and the log told what they could not say."""
    with transaction.atomic():
        lost = ExportRequest.objects.select_for_update().filter(state=ExportState.RUNNING)
        if started_before is not None:
            lost = lost.filter(started_at__lt=started_before)
        for row in lost:
            _failed(row, now)
            making.record(row.requested_by, row.reason, state="stopped", succeeded=False)


def _failed(row: ExportRequest, now: dt.datetime) -> None:
    ExportRequest.objects.filter(pk=row.pk, state=ExportState.RUNNING).update(
        state=ExportState.FAILED, finished_at=now, updated_at=now
    )


def interrupted() -> None:
    """The host's word that no export runs any more, whatever the row says."""
    _close_running(timezone.now())


def run_next(
    *, reserve_bytes: int, zip_bytes: int, say: Callable[[str], Any] = lambda line: None
) -> ExportRequest | None:
    """Make the export somebody waits for. None when nobody does."""
    folder = root()
    if folder is None or not folder.is_dir():
        raise DomainError(f"DATA_EXPORT_ROOT is not a folder: {folder}")
    with transaction.atomic():
        item = (
            ExportRequest.objects.select_for_update(skip_locked=True)
            .filter(state=ExportState.PENDING)
            .first()
        )
        if item is None:
            return None
        item.state = ExportState.RUNNING
        item.started_at = timezone.now()
        item.save(update_fields=["state", "started_at", "updated_at"])
    actor = item.requested_by
    try:
        # Asked again: hours may have passed since the page asked.
        if not making.may_export(actor):
            making.record_refusal(actor)
            raise DomainError("The account that asked may no longer export.")
        try:
            export = Export(folder, reserve_bytes=reserve_bytes, zip_bytes=zip_bytes, say=say)
        except BaseException:
            making.record(actor, item.reason, state="stopped", succeeded=False)
            raise
        report = making.make(export, actor=actor, reason=item.reason)
    except BaseException:
        # What stopped it is in the log already (`making`).
        _failed(item, timezone.now())
        raise
    now = timezone.now()
    ExportRequest.objects.filter(pk=item.pk, state=ExportState.RUNNING).update(
        state=ExportState.READY,
        finished_at=now,
        updated_at=now,
        expires_at=now + KEPT,
        folder=export.final.name,
        complete=report.complete,
        teemad=len(export.teemad),
        # The lines of `failid.csv` that have a file behind them.
        files=export.files.count - export.missing.count,
        parts=_listed(export.final),
    )
    item.refresh_from_db()
    return item


def _listed(folder: Path) -> list[dict[str, Any]]:
    """The overview first, then the Teemad, what has no Teema, and the two text files."""

    def place(path: Path) -> tuple[int, str]:
        for number, start in enumerate(("ulevaade", "teemad-", "teemata")):
            if f"-{start}" in path.name:
                return number, path.name
        return 3, path.name

    return [
        {"name": path.name, "size": path.stat().st_size}
        for path in sorted(folder.iterdir(), key=place)
    ]


# -- the operator ----------------------------------------------------------------------


def _left_behind(now: dt.datetime) -> bool:
    """A deleted export's folder that `tidy` has not managed to remove in an hour."""
    folder = root()
    if folder is None:
        return False
    deleted = ExportRequest.objects.filter(
        state=ExportState.DELETED, updated_at__lt=now - dt.timedelta(hours=1)
    ).exclude(folder="")
    return any((folder / name).exists() for name in deleted.values_list("folder", flat=True))


def health(now: dt.datetime | None = None) -> tuple[bool, str]:
    """For `production_status`: a request nobody runs, or files that should be gone."""
    now = now or timezone.now()
    if root() is None:
        return True, "off"
    if ExportRequest.objects.filter(
        state=ExportState.PENDING, requested_at__lt=now - WAITED_TOO_LONG
    ).exists():
        return False, "a requested export has not been started for a day"
    if ExportRequest.objects.filter(
        state=ExportState.READY, expires_at__lt=now - dt.timedelta(days=1)
    ).exists():
        return False, "an export past its days has not been deleted"
    if _left_behind(now):
        return False, "the files of a deleted export are still on the disk"
    return True, ""

"""An administrator asks for a version, and the server's updater says what came of it (ADR 0275).

The page writes one row: who, which exact release, tonight or now. The updater on the host
looks for one every minute, compares it with the release it verified itself, and moves the
row's state. It believes nothing else that stands here.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.errors import DomainError
from app.core.nightly_schedule import TALLINN
from app.version_update import reports
from app.version_update.models import NEXT, OPEN, Reason, State, UpdateRequest, When

#: Between the press and the closing: time to save what one is writing.
WARNING = dt.timedelta(minutes=10)
#: «Now» that could not start by then does not start at all.
NOW_LASTS = dt.timedelta(minutes=30)


def next_night(now: dt.datetime, start: dt.time, end: dt.time) -> tuple[dt.datetime, dt.datetime]:
    """The night hours that are running, when the warning still fits in them, or the next ones."""
    today = now.astimezone(TALLINN).date()
    for days in (-1, 0, 1, 2):
        first = today + dt.timedelta(days=days)
        last = first if start < end else first + dt.timedelta(days=1)
        opens = dt.datetime.combine(first, start, TALLINN).astimezone(dt.UTC)
        closes = dt.datetime.combine(last, end, TALLINN).astimezone(dt.UTC)
        begins = max(opens, now + WARNING)
        if begins < closes:
            return begins, closes
    raise DomainError("No night hours.")


def open_request() -> UpdateRequest | None:
    return UpdateRequest.objects.filter(state__in=OPEN).select_related("requested_by").first()


def finished() -> QuerySet[UpdateRequest]:
    """The requests that are over, newest first."""
    return UpdateRequest.objects.exclude(state__in=OPEN).select_related("requested_by")


def failure(report: reports.Report) -> UpdateRequest | None:
    """The last request, when it failed and that still stands.

    It does not when another version is offered, or when a person repaired it since, so that
    the version that failed is the one that runs.
    """
    last = finished().first()
    if last is None or last.state not in (State.WENT_BACK, State.FAILED):
        return None
    if report.offer and report.offer.sequence != last.sequence:
        return None
    if last.state == State.FAILED and report.version == last.version:
        return None
    return last


def closes_at(now: dt.datetime | None = None) -> dt.datetime | None:
    """When the site closes, for everybody who has it open: told ``WARNING`` ahead."""
    now = now or timezone.now()
    item = UpdateRequest.objects.filter(state__in=(State.PENDING, State.STARTED)).first()
    return item.not_before if item and item.not_before - WARNING <= now else None


def may_be_asked(offer: reports.Offer) -> bool:
    """Not one that needs new host files, and not one that already failed here."""
    return (
        not offer.needs_host_files
        and not UpdateRequest.objects.filter(
            sequence=offer.sequence, state__in=(State.WENT_BACK, State.FAILED)
        ).exists()
    )


def ask(
    *, actor: Any, sequence: int, fingerprint: str, when: str, **request_facts: Any
) -> UpdateRequest | None:
    """Write the request down. None when what the page showed is not what is offered now."""
    now = timezone.now()
    report = reports.latest()
    offer = report.offer if report and not report.silent else None
    if (
        report is None
        or offer is None
        or (offer.sequence, offer.fingerprint) != (sequence, fingerprint)
        or not may_be_asked(offer)
        or when not in When.values
        or (when == When.NIGHT and not offer.night_allowed)
    ):
        return None
    if when == When.NIGHT:
        begins, ends = next_night(now, report.night_from, report.night_until)
    else:
        begins, ends = now + WARNING, now + WARNING + NOW_LASTS
    try:
        with transaction.atomic():
            item = UpdateRequest.objects.create(
                requested_by=actor,
                requested_at=now,
                sequence=offer.sequence,
                fingerprint=offer.fingerprint,
                version=offer.version,
                when=when,
                not_before=begins,
                not_after=ends,
            )
            _record(item, SecurityEventType.VERSION_UPDATE_REQUESTED, actor, **request_facts)
    except IntegrityError:
        return None  # somebody else pressed first
    return item


def cancel(item: UpdateRequest, *, actor: Any, **request_facts: Any) -> bool:
    """Until the updater has started it. False when that was a moment ago."""
    with transaction.atomic():
        if not _move(item.pk, State.CANCELLED, (State.PENDING,)):
            return False
        _record(item, SecurityEventType.VERSION_UPDATE_CANCELLED, actor, **request_facts)
    return True


def _record(item: UpdateRequest, event: str, actor: Any, **request_facts: Any) -> None:
    record_security_event(
        event_type=event,
        actor=actor,
        subject=item,
        detail={"version": item.version, "sequence": item.sequence, "when": item.when},
        **request_facts,
    )


# -- the updater -------------------------------------------------------------------------


def _move(pk: Any, state: str, before: tuple[str, ...], **values: Any) -> bool:
    now = timezone.now()
    if state not in OPEN:
        values.setdefault("finished_at", now)
    return bool(
        UpdateRequest.objects.filter(pk=pk, state__in=before).update(
            state=state, updated_at=now, **values
        )
    )


def due(now: dt.datetime | None = None, *, waiting: str = "") -> UpdateRequest | None:
    """The request whose time has come. One whose time has passed ends here.

    ``waiting`` is why the updater could not start it yet; it is the reason if that was the end.
    """
    now = now or timezone.now()
    item = UpdateRequest.objects.filter(state=State.PENDING).first()
    if item is None or item.not_before > now:
        return None
    if item.not_after <= now:
        _move(item.pk, State.NOT_STARTED, (State.PENDING,), reason=waiting or Reason.LATE)
        return None
    return item


def start(pk: Any) -> bool:
    """Taken, once. False when it was cancelled or is not waiting any more."""
    return _move(pk, State.STARTED, (State.PENDING,), started_at=timezone.now())


def result(pk: Any, state: str, *, reason: str = "", at: dt.datetime | None = None) -> None:
    """What came of it. The same word twice is no fault: the updater repeats it until heard."""
    item = UpdateRequest.objects.filter(pk=pk).first()
    if item is None:
        raise DomainError("There is no such request.")
    if item.state == state:
        return
    before = tuple(old for old, new in NEXT.items() if state in new)
    values: dict[str, Any] = {"reason": reason}
    if state == State.WATCHING:
        values["opened_at"] = at or timezone.now()
    elif at:
        values["finished_at"] = at
    if not _move(pk, state, before, **values):
        raise DomainError(f"A request that is {item.state} does not become {state}.")

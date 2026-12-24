"""What went wrong in the web application, kept so it can be found and fixed (docs/adr/0279).

Two things are recorded: an error no view caught (Django's 500), and a press whose AI or
outside service failed while the person was only shown a sentence (`note`). An ordinary
refusal («Täida see väli») is neither.

**What a record holds** is an allow-list: route names, a reason from `FailureReason`, the
exception's class, the place in our own code, the reader's role, the Teema's id and the
build. Never the exception's message, a form value, an address with its query, a person or
a secret: a message can quote any of them, so it is not read at all.

**It never costs the page anything.** `FailureMiddleware` only remembers the request;
the write happens on `request_finished`, after the answer has gone to the browser, bounded
by its own statement and lock timeouts, and every step swallows its own failure.

**A repeating fault is one row with a count.** The key is the kind of failure, the day, the
role, the Teema and the build; past `ROWS_PER_DAY` new rows a day the Teema is left out, and
past twice that nothing new is stored.

**When the database is what failed**, the record waits in a small file (`_spool`), at most
`SPOOL_MAX_AGE`, and is stored after a later request finds the database back. A record the
table refuses for any other reason is dropped with one warning: it would be refused again.
Django's own ERROR line in the container's log is written either way.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import json
import logging
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.db import InterfaceError, OperationalError, connection, transaction
from django.db.models import F, Max
from django.http import HttpRequest, HttpResponse
from django.urls import Resolver404, resolve
from django.utils import timezone

from app.core import outbound
from app.core.models import FailureReason, RecordedFailure

logger = logging.getLogger(__name__)

RETENTION_DAYS = 90
#: New rows a day before the Teema is dropped from the key; at twice this nothing new is kept.
ROWS_PER_DAY = 500
#: Different failures one request may leave.
PER_REQUEST = 10
STATEMENT_TIMEOUT_MS = 2000
LOCK_TIMEOUT_MS = 1000
SPOOL_MAX_BYTES = 256 * 1024
#: Lines one request stores from the file, and how old a waiting line may grow.
SPOOL_LINES = 100
SPOOL_MAX_AGE = dt.timedelta(hours=24)
#: Seconds between two tries, in one process, to store what waits in the file.
SPOOL_RETRY_SECONDS = 15.0

#: The daily message names a known kind again when it comes back after this long without
#: one, or happens this often since the last message.
BACK_AFTER = dt.timedelta(days=7)
FREQUENT = 20

#: Every address of one Teema, whatever is done there (app/matters/urls.py).
TEEMA_ROUTE = "teemad/<uuid:pk>/"

_NAME = re.compile(r"[^A-Za-z0-9_.:\-]")


@dataclass(frozen=True)
class Failure:
    """One failure as it is stored. Every field is a name or a number, never a text."""

    at: str
    page: str
    route: str
    method: str
    reason: str
    error_type: str = ""
    status: int | None = None
    place: str = ""
    line: int | None = None
    service: str = ""
    role: str = ""
    release: str = ""
    matter_id: str | None = None

    @property
    def kind(self) -> str:
        """The same failure whoever met it, on whichever Teema, day or build."""
        return _digest(
            self.page,
            self.route,
            self.method,
            self.reason,
            self.error_type,
            self.status,
            self.place,
            self.service,
        )


@dataclass
class _Request:
    request: HttpRequest
    found: list[Failure] = field(default_factory=list)
    #: The database is what failed: do not ask it again now.
    database_down: bool = False
    #: The errors already noted: one that is caught, noted and raised on is one failure.
    noted: list[BaseException] = field(default_factory=list)
    #: The Teema the press is about, when the address does not say it (`about`).
    matter_id: Any = None


_current: contextvars.ContextVar[_Request | None] = contextvars.ContextVar(
    "juristid_failures", default=None
)
_last_retry = 0.0


def _digest(*parts: Any) -> str:
    joined = "\x1f".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(joined.encode()).hexdigest()[:32]


def _name(value: Any, limit: int) -> str:
    return _NAME.sub("", str(value or ""))[:limit]


class FailureMiddleware:
    """Remembers the request while it runs. First in the list, so it covers the others."""

    def __init__(self, get_response: Any) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        _current.set(_Request(request))
        return self.get_response(request)


@contextmanager
def off_the_request(request: HttpRequest) -> Iterator[None]:
    """Work a press started that goes on after its answer: its failures are the press's,
    and are written when the work ends."""
    before = _current.get()
    _current.set(_Request(request))
    try:
        yield
    except Exception as error:
        note(error=error)
        raise
    finally:
        finished()
        _current.set(before)


# -- noticing --------------------------------------------------------------------


def unhandled(sender: Any = None, request: HttpRequest | None = None, **kwargs: Any) -> None:
    """`got_request_exception`: an error no view caught. Never raises."""
    import sys

    note(error=sys.exc_info()[1], request=request)


def note(
    *,
    error: BaseException | None = None,
    reason: str = "",
    service: str = "",
    matter_id: Any = None,
    request: HttpRequest | None = None,
) -> None:
    """A failure the person met. Outside a web request it does nothing; it never raises.

    ``reason`` is a `FailureReason`; without one it is read from ``error``'s class.
    """
    try:
        current = _current.get()
        if current is None:
            return
        if error is not None:
            if any(one in current.noted for one in _chain(error)):
                return
            current.noted.append(error)
            if _database_failed(error):
                current.database_down = True
        failure = _describe(
            request or current.request, error, reason, service, matter_id or current.matter_id
        )
        if len(current.found) < PER_REQUEST and failure.kind not in {
            one.kind for one in current.found
        }:
            current.found.append(failure)
    except Exception as problem:  # recording is an aid; the page goes on without it
        _gave_up("noting", problem)


def about(matter_id: Any) -> None:
    """The Teema the rest of this request is about. Never raises."""
    current = _current.get()
    if current is not None:
        current.matter_id = matter_id


def _status(error: BaseException | None) -> int | None:
    """An answer's HTTP status: the model client's or the register reader's own field."""
    for name in ("status_code", "status"):
        value = getattr(error, name, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    return None


def _describe(
    request: HttpRequest, error: BaseException | None, reason: str, service: str, matter_id: Any
) -> Failure:
    route, route_matter = _route(request)
    page, page_matter = _page(request)
    place, line = _place(error)
    # Only somebody already loaded: asking who it is could be another query, and the
    # database may be what failed.
    user = getattr(request, "_cached_user", None)
    return Failure(
        at=timezone.now().isoformat(),
        page=page or route,
        route=route,
        method=_name(request.method, 8),
        reason=reason if reason in FailureReason.values else reason_for(error),
        error_type=_name(type(error).__name__, 80) if error is not None else "",
        status=_status(error),
        place=place,
        line=line,
        service=_name(service, 40),
        role=_name(getattr(user, "role", ""), 24),
        release=_name(settings.APPLICATION_REVISION, 40),
        matter_id=_uuid(matter_id) or route_matter or page_matter,
    )


def _uuid(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value))) if value else None
    except ValueError:
        return None


def _named(path: str) -> tuple[str, str | None]:
    """A path's route name and the Teema it belongs to. The path itself is never kept."""
    try:
        match = resolve(path)
    except Resolver404:
        return "", None
    matter = None
    if TEEMA_ROUTE in match.route:
        matter = _uuid(match.kwargs.get("pk"))
    return _name(match.view_name, 100), matter


def _route(request: HttpRequest) -> tuple[str, str | None]:
    return _named(request.path_info)


def _page(request: HttpRequest) -> tuple[str, str | None]:
    """The page the person was on: htmx says it, else the browser's own referrer."""
    if request.method == "GET" and request.headers.get("HX-Request") != "true":
        return "", None
    address = request.headers.get("HX-Current-URL") or request.headers.get("Referer") or ""
    parts = urlsplit(address)
    if not parts.path or parts.netloc != request.get_host():
        return "", None
    return _named(parts.path)


def _place(error: BaseException | None) -> tuple[str, int | None]:
    """The deepest of our own functions the error passed through."""
    found: tuple[str, int | None] = ("", None)
    trace = error.__traceback__ if error is not None else None
    base = str(settings.BASE_DIR)
    while trace is not None:
        code = trace.tb_frame.f_code
        if code.co_filename.startswith(base):
            path = code.co_filename[len(base) :].replace("\\", "/").lstrip("/")
            if path.startswith("app/"):
                found = (f"{path}:{code.co_name}"[:160], trace.tb_lineno)
        trace = trace.tb_next
    return found


def _chain(error: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    at: BaseException | None = error
    while at is not None and len(chain) < 8 and at not in chain:
        chain.append(at)
        at = at.__cause__ or at.__context__
    return chain


def _database_failed(error: BaseException) -> bool:
    return any(isinstance(one, OperationalError | InterfaceError) for one in _chain(error)[:2])


def reason_for(error: BaseException | None) -> str:
    """The reason from the fixed list, by the error's class and status; never its message."""
    if error is None:
        return FailureReason.OTHER
    if _database_failed(error):
        return FailureReason.DATABASE
    names = {type(one).__name__ for one in _chain(error)[:4]}
    status = _status(error)
    if "NoModelKey" in names:
        return FailureReason.NO_KEY
    if "OutboundClosed" in names or ("FetchError" in names and outbound.is_closed()):
        return FailureReason.CLOSED
    if names & {"APITimeoutError", "DeadlineExceeded"} or isinstance(error, TimeoutError):
        return FailureReason.TIMEOUT
    if status in (401, 403):
        return FailureReason.REFUSED
    if status in (429, 529):
        return FailureReason.BUSY
    if status is not None and status >= 400:
        return FailureReason.SERVICE_ERROR
    if names & {"APIConnectionError", "FetchError", "URLError"} or isinstance(
        error, ConnectionError
    ):
        return FailureReason.NO_ANSWER
    return FailureReason.PROGRAM


# -- storing ---------------------------------------------------------------------


def finished(sender: Any = None, **kwargs: Any) -> None:
    """`request_finished`: the answer has been sent; now write. Never raises."""
    try:
        current = _current.get()
        _current.set(None)
        if current is None:
            return
        if not current.found:
            if not current.database_down:
                _retry_spool()
            return
        if current.database_down or (connection.in_atomic_block and connection.needs_rollback):
            _spool(current.found)
            return
        _store_or_spool(current.found)
    except Exception as problem:
        _gave_up("storing", problem)


def _store_or_spool(found: list[Failure]) -> None:
    """One at a time, so one the table refuses does not cost the others."""
    for number, failure in enumerate(found):
        try:
            store([failure])
        except Exception as problem:
            if _database_failed(problem):
                _spool(found[number:])  # the database is away: all the rest wait
                return
            _gave_up("storing", problem)


def store(found: list[Failure]) -> None:
    """Add each to its row, in one short transaction with its own time limits."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            cursor.execute(f"SET LOCAL lock_timeout = {LOCK_TIMEOUT_MS}")
        for failure in found:
            _add(failure)


def _add(failure: Failure) -> None:
    at = dt.datetime.fromisoformat(failure.at)
    day = timezone.localdate(at)
    if _count_one(failure, day, at):
        return
    rows = RecordedFailure.objects.filter(day=day).count()
    if rows >= ROWS_PER_DAY and failure.matter_id:
        failure = Failure(**{**asdict(failure), "matter_id": None})
        if _count_one(failure, day, at):
            return
    if rows >= ROWS_PER_DAY * 2:
        logger.warning("failure log: today's rows are full, one failure was not stored")
        return
    values = asdict(failure)
    values.pop("at")
    # Two workers may arrive at once: the second finds the first's row and counts on it.
    RecordedFailure.objects.bulk_create(
        [
            RecordedFailure(
                bucket=_bucket(failure, day),
                kind=failure.kind,
                day=day,
                first_at=at,
                last_at=at,
                count=0,
                **values,
            )
        ],
        ignore_conflicts=True,
    )
    _count_one(failure, day, at)


def _bucket(failure: Failure, day: dt.date) -> str:
    return _digest(failure.kind, day, failure.role, failure.matter_id, failure.release)


def _count_one(failure: Failure, day: dt.date, at: dt.datetime) -> bool:
    from django.db.models.functions import Greatest, Least

    return bool(
        RecordedFailure.objects.filter(bucket=_bucket(failure, day)).update(
            count=F("count") + 1,
            last_at=Greatest(F("last_at"), at),
            first_at=Least(F("first_at"), at),
        )
    )


def _spool_file() -> Path:
    folder = getattr(settings, "FAILURE_SPOOL_DIR", "") or tempfile.gettempdir()
    return Path(folder) / "juristid-failures.jsonl"


def _spool(found: list[Failure]) -> None:
    """Keep them in a small file until the database answers. Same allow-listed fields."""
    try:
        path = _spool_file()
        if path.exists() and path.stat().st_size > SPOOL_MAX_BYTES:
            logger.warning("failure log: the waiting file is full, %s not stored", len(found))
            return
        lines = "".join(json.dumps(asdict(one)) + "\n" for one in found)
        handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(handle, lines.encode())
        finally:
            os.close(handle)
    except Exception as problem:
        _gave_up("keeping", problem)


def _retry_spool() -> None:
    global _last_retry
    if time.monotonic() - _last_retry < SPOOL_RETRY_SECONDS and _last_retry:
        return
    path = _spool_file()
    if not path.exists():
        return
    _last_retry = time.monotonic()
    # Renamed first, so two workers never store the same lines.
    mine = path.with_suffix(f".{uuid.uuid4().hex}")
    try:
        os.replace(path, mine)
    except OSError:
        return
    found, lost = [], 0
    oldest = timezone.now() - SPOOL_MAX_AGE
    for line in mine.read_text(encoding="utf-8").splitlines():
        try:
            failure = Failure(**json.loads(line))
            fresh = dt.datetime.fromisoformat(failure.at) >= oldest
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            found.append(failure)
        else:
            lost += 1
    mine.unlink(missing_ok=True)
    if lost:
        logger.warning("failure log: %s waiting too long or unreadable, not stored", lost)
    if found[SPOOL_LINES:]:
        _spool(found[SPOOL_LINES:])
    _store_or_spool(found[:SPOOL_LINES])


def _gave_up(doing: str, problem: BaseException) -> None:
    """The class only: a message could quote data. An ERROR line would be counted as a
    second failure of the application, so this is a warning."""
    try:
        logger.warning("failure log: %s failed: %s", doing, type(problem).__name__)
    except Exception:  # noqa: S110 - nothing is left to tell
        pass


# -- reading and retention -------------------------------------------------------


def untold(*, mark: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What the daily message has not said: the kinds never met before, and the known ones
    that came back (`BACK_AFTER`) or are frequent (`FREQUENT`). ``times`` counts what happened
    since the last message. ``mark`` remembers that all of it has now been looked at, the
    ordinary ones too; call it inside a transaction with the telling."""
    fresh: dict[str, list[RecordedFailure]] = {}
    for row in RecordedFailure.objects.filter(count__gt=F("told")).order_by("first_at", "pk"):
        fresh.setdefault(row.kind, []).append(row)
    # The rows already looked at, whole or in part: when each kind was last met before.
    before = dict(
        RecordedFailure.objects.filter(kind__in=fresh, told__gt=0)
        .values_list("kind")
        .annotate(last=Max("last_at"))
        .order_by()
    )
    new: list[dict[str, Any]] = []
    again: list[dict[str, Any]] = []
    for kind, rows in fresh.items():
        times = sum(row.count - row.told for row in rows)
        entry = {
            "kind": kind,
            "page": rows[0].page,
            "route": rows[0].route,
            "method": rows[0].method,
            "reason": rows[0].reason,
            "times": times,
        }
        if kind not in before:
            new.append(entry)
        elif times >= FREQUENT or rows[0].first_at - before[kind] >= BACK_AFTER:
            again.append(entry)
    if mark:
        for rows in fresh.values():
            for row in rows:
                RecordedFailure.objects.filter(pk=row.pk).update(told=row.count)
    for entries in (new, again):
        entries.sort(key=lambda entry: (-entry["times"], entry["kind"]))
    return new, again


def purge_expired(*, now: dt.datetime | None = None, dry_run: bool = False) -> int:
    """Delete the rows older than the retention; how many went."""
    day = timezone.localdate(now or timezone.now()) - dt.timedelta(days=RETENTION_DAYS)
    old = RecordedFailure.objects.filter(day__lt=day)
    return old.count() if dry_run else int(old.delete()[0])

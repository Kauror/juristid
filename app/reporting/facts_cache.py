"""The whole-register opinion facts, kept between requests while nothing they read changed.

`opinions.matter_facts(user)` and `opinions.opinion_facts(user)` read every
Teema the reader may see and build one frozen fact per Teema and per opinion:
0.2–0.4 s on each of Minu asjad, Osakond, Minu nädal, Minu statistika and the
Statistika pages (production, 2026-12-15, _worklogs/speed-2026-12-15), for an
answer that changes only when somebody saves or the nightly sync runs.

**The version.** Every writing transaction on a table those functions read
leaves one row in `reporting_factschange` (`reporting/0006`, a statement-level
trigger), visible exactly when its data is. `version()` is the generation of
prunes and the count of rows: between prunes the rows only grow, so the count
moves with every commit, a late commit of an earlier transaction included, and a
prune moves the generation in its own transaction. The newest id rides along,
so what a transaction that later rolled back saw is never anybody else's key,
and a reader inside an atomic block, or in a transaction that has written
anything, does not use the cache at all — except inside `reading_only()`: a
block its caller opened only to bound its statements («Küsi» runs every tool in
one, QA w3-04) asks the version, which is ``None`` once it has written.

**Never older than its key.** The version is read *before* the facts. Anything
committed in between makes the facts newer than the key, never older, and moves
the version for every later reader, so no reader is served something older than
what it would have read itself.

**What is kept.** Per process, at most `MAX_ENTRIES` answers, keyed by the
reader, whether the read leaves «Piiratud» out (docs/adr/0282), the version and
the local date. The facts are frozen dataclasses; the
containers are copied on the way out, so a caller that sorts or extends what it
was given changes nothing here.

**Never under break-glass.** A reader with an active break-glass grant reads
the database every time, so the grant's clock and its audit record hold.

**Off without a deploy.** `REPORTING_FACTS_CACHE=0` in the environment (a
restart of `web`), and every call reads the database as before.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from django.conf import settings
from django.db import connection
from django.utils import timezone

from app.core.authorization import restricted_is_left_out

#: Answers kept per process: a few readers × the four answers.
MAX_ENTRIES = 32


_entries: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_lock = threading.Lock()
_reading_only: ContextVar[bool] = ContextVar("facts_cache_reading_only", default=False)


@contextmanager
def reading_only() -> Iterator[None]:
    """Let the cache serve readers inside the atomic block this wraps (QA w3-04).

    For a caller that opens a transaction only to bound its statements and
    writes nothing in it. Should it write after all, `version()` is ``None``
    from then on and every read goes to the database, as in autocommit.
    """
    token = _reading_only.set(True)
    try:
        yield
    finally:
        _reading_only.reset(token)


def enabled() -> bool:
    return bool(getattr(settings, "REPORTING_FACTS_CACHE", True))


def version() -> tuple[int, int, int] | None:
    """``(generation, rows, newest row)`` of the change log, as this session sees it now.

    ``None`` inside a transaction that has written anything: the log keeps one
    row per transaction, so a second write in the same transaction would change
    the facts without changing the version. Such a reader reads the database.
    The newest row's id rides along with the count for the same reason in the
    other direction: nobody else ever sees a rolled-back transaction's row.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_current_xact_id_if_assigned() IS NOT NULL, "
            "(SELECT generation FROM reporting_factsgeneration WHERE id = 1), "
            "count(*), coalesce(max(id), 0) FROM reporting_factschange"
        )
        writing, generation, rows, newest = cursor.fetchone()
    if writing:
        return None
    return int(generation or 0), int(rows), int(newest)


def _reader_key(user: Any) -> Any:
    pk = getattr(user, "pk", None)
    if pk is None or not getattr(user, "is_authenticated", False):
        return None
    return pk


def _under_break_glass(user: Any) -> bool:
    """Whether a break-glass grant is active for ``user`` right now.

    Such a reader is never served from the cache: a grant is time-bounded, so
    what it lets through changes with the clock and not with any table, and
    every read it lets through must leave its `BREAK_GLASS_USED` record
    (docs/adr/0181), which only the read itself writes.
    """
    from app.core.authorization import active_break_glass_grant_id

    return active_break_glass_grant_id(user) is not None


def kept[T](name: str, user: Any, build: Callable[[], T], copy: Callable[[T], T]) -> T:
    """``build()``'s answer for ``user``, kept while the facts' tables are unchanged."""
    reader = _reader_key(user)
    if reader is None or not enabled():
        return build()
    if connection.in_atomic_block and not _reading_only.get():
        # Inside an atomic block the transaction may already have written, and
        # finding out costs a query on every call: such a reader reads the
        # database, unless its caller said the block only reads. Requests run
        # in autocommit (no ATOMIC_REQUESTS).
        return build()
    current = version()
    if current is None or _under_break_glass(user):
        return build()
    key = (name, reader, restricted_is_left_out(), current, timezone.localdate())
    with _lock:
        if key in _entries:
            _entries.move_to_end(key)
            return copy(_entries[key])
    value = build()
    with _lock:
        _entries[key] = value
        _entries.move_to_end(key)
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)
    return copy(value)


def clear() -> None:
    with _lock:
        _entries.clear()

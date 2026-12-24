"""«Käivita kohe» on Haldus → AI abilised, off the request (docs/adr/0255, amendment 24.12.2026).

A helper that reads a bill's files takes minutes, and nobody waits behind the program: the
press starts a thread and the page is back at once. What the page says of a run is in the
cache for a day.

**One run at a time**, whichever helper, web process or administrator: the run holds one
PostgreSQL advisory lock on a connection of its own, taken before the press is answered.
A process that dies loses the connection and with it the lock, so a run without a result
whose lock nobody holds has broken off. The nightly step takes the same lock (`night`).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from app.ai_helpers import runner
from app.ai_helpers.enums import Helper
from app.core import failures
from app.register_watch import ai_call
from app.register_watch.sources import http

logger = logging.getLogger(__name__)

#: `pg_try_advisory_lock`'s two keys.
LOCK = (26_520_266, 1)
#: A run's time, near the nightly step's own; what is not reached waits for the next run.
LIMIT_SECONDS = 20 * 60
#: How long the nightly step waits for a run that a person started.
NIGHT_WAITS = 60
KEPT_SECONDS = 24 * 60 * 60
THREAD = "juristid-ai-helper"

NOW_KEY = "ai-helpers:now"
LAST_KEY = "ai-helpers:last:{helper}"

BUSY = "Üks abiline juba töötab. Proovi uuesti, kui see on valmis."


def _take() -> Any:
    """The lock on a new connection of its own, or None when somebody else holds it."""
    own = connection.copy()
    try:
        with own.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", LOCK)
            held = bool(cursor.fetchone()[0])
    except BaseException:
        own.close()
        raise
    if not held:
        own.close()
        return None
    own.inc_thread_sharing()  # taken by the request, let go by the thread
    return own


def running() -> bool:
    """Whether a run holds the lock, here or in any other process."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            " AND classid = %s AND objid = %s AND objsubid = 2)",
            LOCK,
        )
        return bool(cursor.fetchone()[0])


def start(helper: str, request: Any) -> bool:
    """Start one small run of ``helper``; False when a run is going on already."""
    held = _take()
    if held is None:
        return False
    run = uuid.uuid4().hex
    try:
        cache.set(NOW_KEY, run, KEPT_SECONDS)
        cache.set(
            LAST_KEY.format(helper=helper), {"run": run, "started": timezone.now()}, KEPT_SECONDS
        )
        if not getattr(settings, "AI_HELPERS_IN_BACKGROUND", True):
            _work(helper, run, held, request)
            return True
        transaction.on_commit(
            lambda: threading.Thread(
                target=_off_the_request, args=(helper, run, held, request), name=THREAD, daemon=True
            ).start()
        )
    except BaseException:
        held.close()
        raise
    return True


def _off_the_request(helper: str, run: str, held: Any, request: Any) -> None:
    try:
        _work(helper, run, held, request)
    finally:
        connection.close()


def _work(helper: str, run: str, held: Any, request: Any) -> None:
    """The run and its result. Never raises; without a result the page says it broke off."""
    key = LAST_KEY.format(helper=helper)
    try:
        with (
            failures.off_the_request(request),
            http.run_deadline(LIMIT_SECONDS),
            ai_call.by_button(),
        ):
            result = runner.run_one(helper, limit=runner.NOW_LIMIT)
        started = (cache.get(key) or {}).get("started")
        cache.set(
            key,
            {"run": run, "started": started, "done": timezone.now(), "result": result.as_dict()},
            KEPT_SECONDS,
        )
    except Exception as error:
        logger.error("kaivita kohe: %s broke off: %s", helper, type(error).__name__)
    finally:
        held.close()


def _clock(moment: Any) -> str:
    local = timezone.localtime(moment)
    return f"{local.hour}.{local:%M}"


def shown(helper: str) -> str:
    """What the page says of ``helper``'s last run in a day, or ""."""
    last = cache.get(LAST_KEY.format(helper=helper))
    if not last:
        return ""
    result = last.get("result")
    if result is None:
        # The lock first: a run that ends between the two reads has its result in the second.
        if running() and cache.get(NOW_KEY) == last["run"]:
            return f"Käivitus kell {_clock(last['started'])}. Tulemus ilmub siia."
        last = cache.get(LAST_KEY.format(helper=helper)) or last
        result = last.get("result")
    if result is None:
        return f"Kell {_clock(last['started'])} alustatud töö katkes. Käivita uuesti."
    if result["state"] != runner.DONE:
        return not_started(helper, result["state"])
    return (
        f"Kell {_clock(last['done'])} valmis: vaadati {result['considered']}, "
        f"saadeti mudelile {result['sent']}, uusi ettepanekuid {result['kept']}, "
        f"kontrolli ei läbinud {result['rejected']}, ebaõnnestus {result['failed']}."
    )


def not_started(helper: str, state: str) -> str:
    return f"«{Helper(helper).label}» ei käivitunud: {state}."


@contextlib.contextmanager
def night(say: Callable[[str], Any]) -> Iterator[None]:
    """The nightly step's hold on the lock. A run a person started gets `NIGHT_WAITS`
    seconds to end; then the night goes on beside it, since it has its own time to keep.
    What both ask about is saved once, whoever is first."""
    until = time.monotonic() + NIGHT_WAITS
    held = _take()
    while held is None and time.monotonic() < until:
        time.sleep(2)
        held = _take()
    if held is None:
        say("a run started by «Käivita kohe» is still going on; running beside it")
    else:
        cache.set(NOW_KEY, "night", KEPT_SECONDS)
    try:
        yield
    finally:
        if held is not None:
            held.close()

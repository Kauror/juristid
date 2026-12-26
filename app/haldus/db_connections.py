"""Who connects to the database, and who failed to (security audit H-03, 13.12.2026; docs/adr/0257).

PostgreSQL writes its own log (``logging_collector``) as JSON lines into a directory that the
`db` container owns and `web` mounts read-only: one file per weekday, overwritten a week later,
so the log never grows past seven days (deploy/unraid-main/compose.yml). With
``log_connections=authorization`` and ``log_disconnections=on`` every session leaves one line when
it starts and one when it ends, and a refused sign-in is a FATAL line PostgreSQL writes anyway.

This module only reads. It keeps three kinds of line and nothing else: an authorised connection,
a disconnection, and a refused sign-in. A line's statement, detail or query is never read into the
result, because an ordinary ERROR line in the same file may quote a statement with business data
in it. Only the time, the kind, the login, the database, the client address, the application name
and, for a refusal, PostgreSQL's one-line reason are shown.

Bounded: at most `TAIL_BYTES` from the end of each file and `MAX_EVENTS` events in all. With no
directory configured (``JURISTID_DB_LOG_DIR`` empty: laptops, CI) the page says the log is off.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Read at most this much from the end of each day's file.
TAIL_BYTES = 4 * 1024 * 1024
#: Show at most this many events.
MAX_EVENTS = 300
#: The files PostgreSQL writes with ``log_filename=postgresql-%a.log`` and ``jsonlog``.
FILE_PATTERN = "postgresql-*.json"
REASON_MAX = 200

CONNECTED = "connected"
DISCONNECTED = "disconnected"
REFUSED = "refused"
LABELS = {
    CONNECTED: "Ühendus",
    DISCONNECTED: "Lõpp",
    REFUSED: "Keelduti",
}

#: The FATAL messages of a sign-in PostgreSQL refused (PostgreSQL 18 wording).
_REFUSAL = re.compile(
    r"(password authentication failed|authentication failed for user|no pg_hba\.conf entry"
    r"|role \".*\" does not exist|database \".*\" does not exist"
    r"|role \".*\" is not permitted to log in|too many connections)",
    re.IGNORECASE,
)
_SESSION_TIME = re.compile(r"session time: (\d+):(\d{2}):(\d{2})")


@dataclass(frozen=True)
class Event:
    at: dt.datetime | None
    kind: str
    user: str
    database: str
    client: str
    application: str
    reason: str = ""
    duration: str = ""

    @property
    def label(self) -> str:
        return LABELS[self.kind]


@dataclass(frozen=True)
class Overview:
    enabled: bool
    problem: str
    events: list[Event]
    refused_day: int
    refused_week: int
    refused_by_login: list[tuple[str, int]]
    connected_day: int


def log_dir() -> Path | None:
    raw = str(getattr(settings, "JURISTID_DB_LOG_DIR", "") or "").strip()
    return Path(raw) if raw else None


def _timestamp(value: Any) -> dt.datetime | None:
    """jsonlog's ``"2026-12-13 04:09:19.322 UTC"``; the server logs in UTC (``log_timezone``)."""
    text = str(value or "").strip()
    stamp, _, zone = text.rpartition(" ")
    if zone.upper() not in ("UTC", "GMT"):
        return None
    try:
        return dt.datetime.fromisoformat(stamp).replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def _duration(message: str) -> str:
    match = _SESSION_TIME.search(message)
    if not match:
        return ""
    hours, minutes, seconds = (int(part) for part in match.groups())
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"


def classify(row: dict[str, Any]) -> Event | None:
    """One log line as an event, or None for every other kind of line."""
    message = str(row.get("message") or "")
    severity = str(row.get("error_severity") or "").upper()
    if message.startswith("connection authorized:"):
        kind = CONNECTED
    elif message.startswith("disconnection:"):
        kind = DISCONNECTED
    elif severity == "FATAL" and _REFUSAL.search(message):
        kind = REFUSED
    else:
        return None
    return Event(
        at=_timestamp(row.get("timestamp")),
        kind=kind,
        user=str(row.get("user") or ""),
        database=str(row.get("dbname") or ""),
        client=str(row.get("remote_host") or ""),
        application=str(row.get("application_name") or ""),
        reason=" ".join(message.split())[:REASON_MAX] if kind == REFUSED else "",
        duration=_duration(message) if kind == DISCONNECTED else "",
    )


def _tail_lines(path: Path) -> list[str]:
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        start = max(0, size - TAIL_BYTES)
        handle.seek(start)
        data = handle.read()
    lines = data.decode("utf-8", "replace").splitlines()
    if start:
        lines = lines[1:]  # the first line was cut in the middle
    return lines


def read_events(directory: Path) -> list[Event]:
    """Newest first, at most `MAX_EVENTS`, from the files of the last seven days."""
    files = sorted(directory.glob(FILE_PATTERN), key=lambda p: p.stat().st_mtime, reverse=True)
    found: list[Event] = []
    for path in files[:7]:
        for line in _tail_lines(path):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                event = classify(row)
                if event is not None:
                    found.append(event)
    oldest = dt.datetime.min.replace(tzinfo=dt.UTC)
    found.sort(key=lambda e: e.at or oldest, reverse=True)
    return found


def overview(*, now: dt.datetime | None = None) -> Overview:
    directory = log_dir()
    if directory is None:
        return Overview(False, "", [], 0, 0, [], 0)
    try:
        events = read_events(directory)
    except OSError as error:
        logger.warning("db connection log unreadable: %s", type(error).__name__)
        return Overview(True, "Andmebaasi logi ei õnnestunud lugeda.", [], 0, 0, [], 0)
    if directory.is_dir() and not events:
        # The application itself connects every minute, so a log with nothing in it was not
        # read; it is not a day without refusals.
        return Overview(True, "Andmebaasi logi ei õnnestunud lugeda.", [], 0, 0, [], 0)
    moment = now or timezone.now()
    day, week = moment - dt.timedelta(days=1), moment - dt.timedelta(days=7)
    refused = [e for e in events if e.kind == REFUSED and e.at is not None]
    by_login = Counter(e.user or "—" for e in refused if e.at is not None and e.at >= week)
    return Overview(
        enabled=True,
        problem="" if events or directory.is_dir() else "Andmebaasi logi kausta ei leitud.",
        events=events[:MAX_EVENTS],
        refused_day=sum(1 for e in refused if e.at is not None and e.at >= day),
        refused_week=sum(1 for e in refused if e.at is not None and e.at >= week),
        refused_by_login=by_login.most_common(10),
        connected_day=sum(1 for e in events if e.kind == CONNECTED and e.at and e.at >= day),
    )


@dataclass(frozen=True)
class Session:
    user: str
    application: str
    client: str
    started: dt.datetime | None
    state: str


def current_sessions() -> list[Session]:
    """The client sessions open now (``pg_stat_activity``); never their queries."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT usename, application_name, client_addr::text, backend_start, state "
            "FROM pg_stat_activity WHERE backend_type = 'client backend' "
            "AND datname = current_database() "
            "ORDER BY backend_start"
        )
        rows = cursor.fetchall()
    return [
        Session(
            user=str(user or ""),
            application=str(application or ""),
            client=str(client or ""),
            started=started,
            state=str(state or ""),
        )
        for user, application, client, started, state in rows
    ]

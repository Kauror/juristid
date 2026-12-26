"""Haldus → Tarkvara versioonid: every component, the version running, the newest, advisories
(docs/adr/0256).

Two sources, neither of them called from here:

* **the update watch** (docs/adr/0242), handed over once a day by the host monitor
  (`manage.py record_update_watch`): what the repository pins and locks, the newest releases,
  advisories, held lines and an inventory of everything checked;
* **this process**, which knows what is actually running: the installed Python packages, the
  Python interpreter and the PostgreSQL server it is connected to.

A reading that is missing, unreadable or old is said so; it is never shown as «current».
"""

from __future__ import annotations

import datetime as dt
import json
import platform
import re
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from app.software_updates.models import WatchReading

TITLE_RE = re.compile(r"^Update watch: (\d+) security, (\d+) updates? \((\d{4}-\d{2}-\d{2})\)$")
FINGERPRINT_RE = re.compile(r"<!-- update-watch-fingerprint: ([0-9a-f]{0,32}) -->")
DATA_RE = re.compile(r"<!-- update-watch-data: (\{.*?\}) -->", re.S)
#: The issue list the host hands over is a few kilobytes; anything far larger is not it.
MAX_BYTES = 1024 * 1024
#: The watch runs daily (docs/adr/0242, amendment 12.12.2026).
WATCH_STALE_DAYS = 3
#: The monitor hands over once a day at 04:05 UTC.
HANDOVER_STALE_HOURS = 36
_VERSION = re.compile(r"^[0-9A-Za-z.+_:\-]{1,80}$")
_NAME = re.compile(r"^[0-9A-Za-z.+_:/@\-]{1,200}$")

# -- the hand-over ----------------------------------------------------------------------


@dataclass
class Parsed:
    readable: bool
    problem: str = ""
    watch_date: dt.date | None = None
    security: int = 0
    updates: int = 0
    fingerprint: str = ""
    data: dict[str, Any] = field(default_factory=dict)


def parse(raw: bytes) -> Parsed:
    """The issue list (GitHub's JSON, as the monitor fetched it) → the watch's verdict and data."""
    if not raw.strip():
        return Parsed(False, "GitHub ei vastanud või vastus oli tühi")
    if len(raw) > MAX_BYTES:
        return Parsed(False, "vastus on liiga suur")
    try:
        issues = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return Parsed(False, "vastus ei ole loetav JSON")
    if not isinstance(issues, list) or not issues or not isinstance(issues[0], dict):
        return Parsed(False, "avatud «update-watch» teemat ei leitud")
    issue = issues[0]
    title = issue.get("title") if isinstance(issue.get("title"), str) else ""
    match = TITLE_RE.match(title or "")
    if not match:
        return Parsed(False, "teema pealkiri ei ole uuenduste jälgija oma")
    security, updates, day = match.groups()
    body = issue.get("body") if isinstance(issue.get("body"), str) else ""
    fingerprint = FINGERPRINT_RE.search(body or "")
    parsed = Parsed(
        True,
        watch_date=dt.date.fromisoformat(day),
        security=int(security),
        updates=int(updates),
        fingerprint=fingerprint.group(1) if fingerprint else "",
    )
    found = DATA_RE.search(body or "")
    if found:
        try:
            parsed.data = clean_data(json.loads(found.group(1)))
        except ValueError:
            parsed.problem = "andmeplokk ei ole loetav; näha on ainult arvud"
    else:
        parsed.problem = "jälgija ei kirjutanud veel andmeplokki; näha on ainult arvud"
    return parsed


def _text(value: Any, pattern: re.Pattern[str] | None = None, limit: int = 300) -> str:
    if not isinstance(value, str):
        return ""
    value = value[:limit]
    if pattern is not None and not pattern.match(value):
        return ""
    return value


def clean_data(document: Any) -> dict[str, Any]:
    """Keep only the fields the page shows, as short plain strings: the issue is public and
    anyone with write access to the repository could edit it, so nothing in it is trusted."""
    if not isinstance(document, dict):
        raise ValueError("not an object")

    def rows(key: str, fields: dict[str, re.Pattern[str] | None]) -> list[dict[str, str]]:
        found = document.get(key)
        if not isinstance(found, list):
            return []
        cleaned = []
        for row in found[:500]:
            if isinstance(row, dict):
                cleaned.append({name: _text(row.get(name), rule) for name, rule in fields.items()})
        return cleaned

    errors = document.get("errors")
    errors = errors if isinstance(errors, list) else []
    return {
        "advisories": rows(
            "advisories", {"package": _NAME, "version": _VERSION, "id": _NAME, "fixed": None}
        ),
        "packages": rows(
            "packages", {"package": _NAME, "current": _VERSION, "newest": _VERSION, "kind": _NAME}
        ),
        "images": rows("images", {"image": _NAME, "kind": None, "detail": None, "where": None}),
        "vendored": rows(
            "vendored", {"name": _NAME, "current": _VERSION, "newest": _VERSION, "kind": _NAME}
        ),
        "held": rows(
            "held", {"package": _NAME, "current": _VERSION, "newest": _VERSION, "reason": None}
        ),
        "inventory": rows(
            "inventory",
            {"kind": _NAME, "name": _NAME, "current": None, "newest": None, "status": _NAME},
        ),
        "errors": [_text(e) for e in errors[:50] if isinstance(e, str)],
    }


def record(raw: bytes, host: dict[str, str]) -> WatchReading:
    """Store one hand-over (readable or not) and keep the newest `WatchReading.KEEP`."""
    parsed = parse(raw)
    host = {k: _text(v, _VERSION) for k, v in host.items() if k in {"unraid", "docker"}}
    with transaction.atomic():
        reading = WatchReading.objects.create(
            readable=parsed.readable,
            problem=parsed.problem[:200],
            watch_date=parsed.watch_date,
            security=parsed.security,
            updates=parsed.updates,
            fingerprint=parsed.fingerprint,
            data=parsed.data,
            host=host,
        )
        stale = WatchReading.objects.order_by("-read_at", "-pk").values_list("pk", flat=True)[
            WatchReading.KEEP :
        ]
        WatchReading.objects.filter(pk__in=list(stale)).delete()
    return reading


# -- the page -----------------------------------------------------------------------------

KIND_LABELS = {
    "runtime": "Käituskeskkond",
    "python": "Python'i pakett",
    "image": "Konteineri tõmmis",
    "vendored": "Brauseri teek",
    "host": "Server",
}
ADVISORY = "advisory"
UPDATE = "update"
HELD = "held"
CURRENT = "current"
UNKNOWN = "unknown"
STATUS_LABELS = {
    ADVISORY: "Turvateade",
    UPDATE: "Uuendus saadaval",
    HELD: "Hoitud otsusega",
    CURRENT: "Ajakohane",
    UNKNOWN: "Teadmata",
}
_ORDER = {ADVISORY: 0, UPDATE: 1, UNKNOWN: 2, HELD: 3, CURRENT: 4}


@dataclass(frozen=True)
class Row:
    kind: str
    name: str
    #: What this instance runs (the installed package, the connected server); "" if not seen here.
    running: str
    #: What the repository pins or locks (the watch's reading of main).
    pinned: str
    newest: str
    status: str
    note: str = ""

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def not_deployed(self) -> bool:
        """The repository already has another version than the one running here."""
        return bool(self.running and self.pinned and self.running != self.pinned)


@dataclass
class Overview:
    reading: WatchReading | None
    rows: list[Row]
    advisories: list[dict[str, str]]
    updates: list[dict[str, str]]
    held: list[dict[str, str]]
    errors: list[str]
    #: Why the watch's part is missing or not to be trusted; "" when it is current.
    problem: str

    @property
    def attention(self) -> list[Row]:
        return [r for r in self.rows if r.status in {ADVISORY, UPDATE}]

    @property
    def stale(self) -> bool:
        return bool(self.problem)


def installed_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def postgres_version() -> str:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            (value,) = cursor.fetchone()
    except DatabaseError:
        return ""
    return str(value).split(" ", 1)[0]


def latest() -> WatchReading | None:
    return WatchReading.objects.order_by("-read_at", "-pk").first()


def watch_problem(reading: WatchReading | None, now: dt.datetime | None = None) -> str:
    """Why the watch's part of the page is not current, in one Estonian sentence; "" if it is."""
    now = now or timezone.now()
    if reading is None:
        return (
            "Server pole uuenduste jälgija tulemust veel üle andnud "
            "(igapäevane monitor, docs/adr/0256)."
        )
    if now - reading.read_at > dt.timedelta(hours=HANDOVER_STALE_HOURS):
        when = timezone.localtime(reading.read_at)
        return (
            f"Viimane üleandmine oli {when:%d.%m.%Y %H:%M}; "
            "igapäevane monitor ei ole seda pärast teinud."
        )
    if not reading.readable:
        return f"Viimast jälgija tulemust ei õnnestunud lugeda: {reading.problem}."
    if reading.watch_date and (now.date() - reading.watch_date).days > WATCH_STALE_DAYS:
        return (
            f"Jälgija viimane käivitus oli {reading.watch_date:%d.%m.%Y}; "
            "igapäevane töövoog GitHubis on seisma jäänud."
        )
    return ""


def _image_updates(data: dict[str, Any]) -> list[dict[str, str]]:
    """The server images with something newer, one line each, a newer version before a
    rebuild of the same one."""
    newer = {i["image"]: i["detail"] for i in data.get("images", []) if i["kind"] == "newer tag"}
    tags = {
        entry.get("name", ""): entry.get("current", "")
        for entry in data.get("inventory", [])
        if entry.get("kind") == "image"
    }
    names = dict.fromkeys(i["image"] for i in data.get("images", []) if i["image"])
    return [
        {
            "package": name,
            "current": tags.get(name, ""),
            "newest": newer.get(name, ""),
            "kind": "",
        }
        for name in names
    ]


def overview(now: dt.datetime | None = None) -> Overview:
    reading = latest()
    problem = watch_problem(reading, now)
    data = reading.data if reading and reading.readable else {}
    rows: list[Row] = [
        Row(
            "runtime", "Python", platform.python_version(), "", "", UNKNOWN, "versioon konteineris"
        ),
    ]
    pg = postgres_version()
    rows.append(Row("runtime", "PostgreSQL", pg, "", "", UNKNOWN, "ühendatud andmebaasiserver"))
    inventory = data.get("inventory") or []
    newest_of = {(p["package"]): p["newest"] for p in data.get("packages", []) if p.get("package")}
    held_of = {h["package"]: h["newest"] for h in data.get("held", []) if h.get("package")}
    for entry in inventory:
        kind, name = entry.get("kind", ""), entry.get("name", "")
        if not kind or not name:
            continue
        status = entry.get("status") if entry.get("status") in STATUS_LABELS else UNKNOWN
        running = installed_version(name) if kind == "python" else ""
        note = ""
        if status == HELD and name in held_of:
            note = f"{held_of[name]} on hoitud otsusega"
        newest = entry.get("newest", "") or newest_of.get(name, "")
        rows.append(Row(kind, name, running, entry.get("current", ""), newest, status, note))
    host = reading.host if reading else {}
    for key, label in (("unraid", "Unraid"), ("docker", "Docker Engine")):
        rows.append(
            Row(
                "host",
                label,
                host.get(key, ""),
                "",
                "",
                UNKNOWN,
                "uusimat versiooni näitab Unraidi enda uuendusteade",
            )
        )
    rows.sort(key=lambda r: (_ORDER.get(r.status, 9), r.kind != "runtime", r.kind, r.name.lower()))
    return Overview(
        reading=reading,
        rows=rows,
        advisories=list(data.get("advisories", [])),
        updates=list(data.get("packages", []))
        + [
            {
                "package": v["name"],
                "current": v["current"],
                "newest": v["newest"],
                "kind": v["kind"],
            }
            for v in data.get("vendored", [])
        ]
        + _image_updates(data),
        held=list(data.get("held", [])),
        errors=list(data.get("errors", [])),
        problem=problem,
    )


def signal_text(now: dt.datetime | None = None) -> tuple[str, str]:
    """The Haldus overview's line: (state, text). State is ``problem``, ``unknown`` or ``ok``."""
    reading = latest()
    problem = watch_problem(reading, now)
    if problem or reading is None:
        return "unknown", problem
    if reading.security:
        return "problem", f"Turvateateid {reading.security}; uuendusi saadaval {reading.updates}."
    if reading.updates:
        names = [p["package"] for p in reading.data.get("packages", [])][:3]
        named = (
            f" ({', '.join(names)}{'…' if reading.updates > len(names) else ''})" if names else ""
        )
        return "problem", f"Uuendusi saadaval {reading.updates}{named}; turvateateid pole."
    if reading.data.get("errors"):
        return "unknown", "Ei õnnestunud kontrollida."
    return "ok", "Kõik komponendid on uusimad; turvateateid pole."

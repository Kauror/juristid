"""The updater's report, read strictly: it comes from the host, and a page shows it."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from app.core.errors import DomainError
from app.version_update.models import UpdaterReport

#: The updater reports every quarter of an hour. After a day nothing it said can be relied on.
SILENT_AFTER = dt.timedelta(days=1)

VERSION = re.compile(r"r[1-9][0-9]{0,4}(-[a-z0-9]{1,16})?")
DIGEST = re.compile(r"[0-9a-f]{64}")
CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
KEYS = {"running", "contact_at", "night_from", "night_until", "offer"}
OFFER_KEYS = {
    "sequence",
    "fingerprint",
    "version",
    "published_at",
    "urgent",
    "is_return",
    "night_allowed",
    "needs_host_files",
    "changes",
}


@dataclass(frozen=True)
class Offer:
    """A release that is downloaded, verified and may be installed over what runs."""

    sequence: int
    fingerprint: str
    version: str
    published_at: dt.datetime
    urgent: bool
    is_return: bool
    #: A release that changes data goes only while somebody is there.
    night_allowed: bool
    needs_host_files: bool
    changes: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    received_at: dt.datetime
    version: str
    installed_at: dt.datetime | None
    contact_at: dt.datetime | None
    night_from: dt.time
    night_until: dt.time
    offer: Offer | None

    @property
    def silent(self) -> bool:
        return timezone.now() - self.received_at > SILENT_AFTER


def _moment(value: Any) -> dt.datetime:
    found = dt.datetime.fromisoformat(value)
    if found.tzinfo is None:
        raise ValueError("a time without a zone")
    return found


def _text(value: Any, shape: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not shape.fullmatch(value):
        raise ValueError(f"not {shape.pattern}")
    return value


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("not a yes or no")
    return value


def _offer(raw: dict[str, Any]) -> Offer:
    if set(raw) != OFFER_KEYS:
        raise ValueError("offer: keys differ")
    sequence, lines = raw["sequence"], raw["changes"]
    if type(sequence) is not int or not 1 <= sequence <= 999_999_999:
        raise ValueError("sequence")
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise ValueError("changes")
    return Offer(
        sequence=sequence,
        fingerprint=_text(raw["fingerprint"], DIGEST),
        version=_text(raw["version"], VERSION),
        published_at=_moment(raw["published_at"]),
        urgent=_flag(raw["urgent"]),
        is_return=_flag(raw["is_return"]),
        night_allowed=_flag(raw["night_allowed"]),
        needs_host_files=_flag(raw["needs_host_files"]),
        changes=tuple(lines),
    )


def _read(raw: Any, received_at: dt.datetime) -> Report:
    try:
        if set(raw) != KEYS or set(raw["running"]) != {"version", "installed_at"}:
            raise ValueError("keys differ")
        running, contact = raw["running"], raw["contact_at"]
        installed = running["installed_at"]
        return Report(
            received_at=received_at,
            # The version put there by hand at the first installation has no release name.
            version=_text(running["version"], VERSION) if running["version"] else "",
            installed_at=_moment(installed) if installed else None,
            contact_at=_moment(contact) if contact else None,
            night_from=dt.time.fromisoformat(_text(raw["night_from"], CLOCK)),
            night_until=dt.time.fromisoformat(_text(raw["night_until"], CLOCK)),
            offer=_offer(raw["offer"]) if raw["offer"] is not None else None,
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise DomainError(f"The updater's report cannot be read: {error}") from error


def receive(raw: Any) -> Report:
    """Take a report in place of the one before. One that cannot be read changes nothing."""
    now = timezone.now()
    report = _read(raw, now)
    UpdaterReport.objects.update_or_create(id=1, defaults={"received_at": now, "content": raw})
    return report


def latest() -> Report | None:
    """None where no updater has ever reported: updates are not set up here."""
    row = UpdaterReport.objects.filter(id=1).first()
    if row is None:
        return None
    try:
        return _read(row.content, row.received_at)
    except DomainError:
        return None  # kept from a version that wrote it differently; the next one comes soon

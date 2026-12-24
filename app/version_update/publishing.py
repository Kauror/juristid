"""Publish the version that runs on the test server to the live ones (docs/adr/0277).

Only on a server whose host says that something may be published. The page writes one row; the
host checks for itself what runs, signs with a key only root can use, and hands the signature to
GitHub. The passphrase of that key is typed on the page. It is encrypted at once for the host,
together with the number of this one request, so that it opens nothing for another.
"""

from __future__ import annotations

import base64
import datetime as dt
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.errors import DomainError
from app.version_update.models import Fault, Kind, Publication, PublishingOffer, Step
from app.version_update.reports import (
    DIGEST,
    SILENT_AFTER,
    VERSION,
    _flag,
    _moment,
    _text,
)

#: The host looks every minute. One it has not taken by then ends, and the passphrase with it.
LASTS = dt.timedelta(minutes=10)
#: What RSA-3072 with OAEP and SHA-256 can hold, less the request's number.
LONGEST = 200
OPEN = (Step.WAITING, Step.TAKEN)
KEYS = {
    "sequence",
    "fingerprint",
    "version",
    "is_return",
    "changes",
    "published_at",
    "sealing_key",
}


@dataclass(frozen=True)
class Offer:
    """What runs here, passed the host's checks, and may be published or already is."""

    sequence: int
    fingerprint: str
    version: str
    is_return: bool
    changes: tuple[str, ...]
    published_at: dt.datetime | None
    sealing_key: str


def _key(pem: str) -> rsa.RSAPublicKey:
    key = load_pem_public_key(pem.encode("ascii"))
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 3072:
        raise ValueError("not an RSA key of 3072 bits")
    return key


def _read(raw: Any) -> Offer | None:
    if raw is None:
        return None
    try:
        if set(raw) != KEYS:
            raise ValueError("keys differ")
        sequence, lines, published = raw["sequence"], raw["changes"], raw["published_at"]
        if type(sequence) is not int or not 1 <= sequence <= 999_999_999:
            raise ValueError("sequence")
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise ValueError("changes")
        _key(raw["sealing_key"])
        return Offer(
            sequence=sequence,
            fingerprint=_text(raw["fingerprint"], DIGEST),
            version=_text(raw["version"], VERSION),
            is_return=_flag(raw["is_return"]),
            changes=tuple(lines),
            published_at=_moment(published) if published else None,
            sealing_key=raw["sealing_key"],
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise DomainError(f"What may be published cannot be read: {error}") from error


def receive(raw: Any) -> Offer | None:
    """Take the host's word in place of the one before. ``None``: nothing may be published."""
    offer = _read(raw)
    PublishingOffer.objects.update_or_create(
        id=1, defaults={"received_at": timezone.now(), "content": {"offer": raw}}
    )
    return offer


def latest() -> Offer | None:
    """None where nothing may be published now, which is every live server too."""
    row = PublishingOffer.objects.filter(id=1).first()
    if row is None or timezone.now() - row.received_at > SILENT_AFTER:
        return None
    try:
        return _read(row.content["offer"])
    except DomainError:
        return None


def last(offer: Offer) -> Publication | None:
    """The newest request about this release."""
    return (
        Publication.objects.filter(sequence=offer.sequence, fingerprint=offer.fingerprint)
        .select_related("requested_by")
        .first()
    )


def publisher(offer: Offer) -> Publication | None:
    """The request that published what is published now."""
    return (
        Publication.objects.filter(
            sequence=offer.sequence,
            fingerprint=offer.fingerprint,
            kind=Kind.PUBLISH,
            state=Step.DONE,
        )
        .select_related("requested_by")
        .first()
    )


def usable(passphrase: str) -> bool:
    """One line that fits. Whether it is the right one, only the host finds out."""
    return passphrase.isprintable() and 1 <= len(passphrase.encode()) <= LONGEST


@sensitive_variables("passphrase")
def seal(passphrase: str, number: Any, pem: str) -> str:
    oaep = padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), None)
    return base64.b64encode(_key(pem).encrypt(f"{number}\n{passphrase}".encode(), oaep)).decode()


@sensitive_variables("passphrase")
def publish(
    *,
    actor: Any,
    sequence: int,
    fingerprint: str,
    urgent: bool,
    passphrase: str,
    **request_facts: Any,
) -> Publication | None:
    """None when it is not what may be published now, or somebody else was first."""
    offer = latest()
    if (
        offer is None
        or offer.published_at
        or (offer.sequence, offer.fingerprint) != (sequence, fingerprint)
        or not usable(passphrase)
    ):
        return None
    item = _new(offer, Kind.PUBLISH, actor, urgent=urgent)
    item.sealed = seal(passphrase, item.pk, offer.sealing_key)
    return _write(item, SecurityEventType.VERSION_PUBLISHED, actor, **request_facts)


def withdraw(
    *, actor: Any, sequence: int, fingerprint: str, **request_facts: Any
) -> Publication | None:
    """Take the published version back. It needs no passphrase: it can only remove an offer."""
    offer = latest()
    if (
        offer is None
        or offer.published_at is None
        or (offer.sequence, offer.fingerprint) != (sequence, fingerprint)
    ):
        return None
    item = _new(offer, Kind.WITHDRAW, actor)
    return _write(item, SecurityEventType.VERSION_WITHDRAWN, actor, **request_facts)


def _new(offer: Offer, kind: str, actor: Any, *, urgent: bool = False) -> Publication:
    now = timezone.now()
    return Publication(
        requested_by=actor,
        requested_at=now,
        not_after=now + LASTS,
        kind=kind,
        sequence=offer.sequence,
        fingerprint=offer.fingerprint,
        version=offer.version,
        urgent=urgent,
    )


def _write(item: Publication, event: str, actor: Any, **request_facts: Any) -> Publication | None:
    _expire()
    try:
        with transaction.atomic():
            item.save(force_insert=True)
            record_security_event(
                event_type=event,
                actor=actor,
                subject=item,
                detail={"version": item.version, "sequence": item.sequence, "urgent": item.urgent},
                **request_facts,
            )
    except IntegrityError:
        return None
    return item


# -- the host ----------------------------------------------------------------------------


def _move(pk: Any, before: str, state: str, **values: Any) -> bool:
    now = timezone.now()
    if state not in OPEN:
        values["finished_at"] = now
    return bool(
        Publication.objects.filter(pk=pk, state=before).update(
            state=state, sealed="", updated_at=now, **values
        )
    )


def _expire() -> None:
    late = Publication.objects.filter(state=Step.WAITING, not_after__lte=timezone.now())
    for item in late:
        _move(item.pk, Step.WAITING, Step.FAILED, reason=Fault.LATE)


def due() -> Publication | None:
    """The request the host should look at. One it came too late for ends here."""
    _expire()
    return Publication.objects.filter(state=Step.WAITING).first()


def take(pk: Any) -> str | None:
    """The sealed passphrase, once: it is gone from the row with this. None when it is over.

    Empty for a withdrawal.
    """
    with transaction.atomic():
        item = Publication.objects.select_for_update().filter(pk=pk, state=Step.WAITING).first()
        if item is None or item.not_after <= timezone.now():
            return None
        _move(pk, Step.WAITING, Step.TAKEN)
        return item.sealed


def result(pk: Any, state: str, *, reason: str = "") -> None:
    """What came of it. The same word twice is no fault: the host repeats it until heard."""
    item = Publication.objects.filter(pk=pk).first()
    if item is None:
        raise DomainError("There is no such publication.")
    if item.state == state:
        return
    if state not in (Step.DONE, Step.FAILED) or not _move(pk, Step.TAKEN, state, reason=reason):
        raise DomainError(f"A publication that is {item.state} does not become {state}.")

"""What the server's updater offers, and what an administrator asked of it (docs/adr/0275)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models

from app.core.models import BaseModel


class UpdaterReport(models.Model):
    """The updater's last word: what runs, what it has ready to install. One row, replaced whole."""

    received_at = models.DateTimeField()
    content = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="version_update_one_report")
        ]

    def __str__(self) -> str:
        return f"{self.received_at:%Y-%m-%d %H:%M}"


class When(models.TextChoices):
    NIGHT = "NIGHT", "Täna öösel"
    NOW = "NOW", "Kohe"


class State(models.TextChoices):
    PENDING = "PENDING", "Ootab"
    STARTED = "STARTED", "Algab"
    WATCHING = "WATCHING", "Jälgimisel"
    INSTALLED = "INSTALLED", "Paigaldatud"
    WENT_BACK = "WENT_BACK", "Eelmine versioon taastatud"
    #: Open, and something does not work: a person decides what happens next.
    FAILED = "FAILED", "Ebaõnnestus"
    NOT_STARTED = "NOT_STARTED", "Ei alanud"
    CANCELLED = "CANCELLED", "Tühistatud"


#: Which state may follow which. The migration's trigger holds the same table in the database.
NEXT: dict[str, frozenset[str]] = {
    State.PENDING: frozenset({State.STARTED, State.NOT_STARTED, State.CANCELLED}),
    State.STARTED: frozenset(
        {State.WATCHING, State.INSTALLED, State.WENT_BACK, State.FAILED, State.NOT_STARTED}
    ),
    State.WATCHING: frozenset({State.INSTALLED, State.WENT_BACK, State.FAILED}),
}
OPEN = tuple(NEXT)


class Reason(models.TextChoices):
    """Why it did not start. Anything else has no words of its own on the page."""

    SPACE = "SPACE", "Serveris ei ole piisavalt vaba ruumi"
    BUSY = "BUSY", "Server on muu tööga hõivatud"
    NO_CONTACT = "NO_CONTACT", "GitHub ei vasta"
    WITHDRAWN = "WITHDRAWN", "Versioon on tagasi võetud"
    LATE = "LATE", "Aeg sai läbi"


class UpdateRequest(BaseModel):
    """Who asked for which exact version and when; what came of it is the updater's to say.

    Who, which and when never change after the press, and no row is deleted: a trigger holds
    that against the commands the updater runs too.
    """

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField()
    sequence = models.PositiveIntegerField()
    #: SHA-256 of the signed `release.json` the page showed.
    fingerprint = models.CharField(max_length=64)
    version = models.CharField(max_length=32)
    when = models.CharField(max_length=8, choices=When.choices)
    #: It starts between these two, or not at all.
    not_before = models.DateTimeField()
    not_after = models.DateTimeField()

    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    reason = models.CharField(max_length=16, choices=Reason.choices, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "versiooni uuendamine"
        verbose_name_plural = "versiooni uuendamised"
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(state__in=["PENDING", "STARTED", "WATCHING"]),
                name="version_update_one_open_request",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.version} {self.state}"

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise TypeError("An update request is never deleted.")


# -- on the test server only: what is published to live servers (docs/adr/0280) -----------------


class PublishingOffer(models.Model):
    """The host's last word on what may be published or taken back. One row, replaced whole."""

    received_at = models.DateTimeField()
    content = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="version_update_one_publishing")
        ]

    def __str__(self) -> str:
        return f"{self.received_at:%Y-%m-%d %H:%M}"


class Kind(models.TextChoices):
    PUBLISH = "PUBLISH", "Avaldamine"
    WITHDRAW = "WITHDRAW", "Tagasivõtmine"


class Step(models.TextChoices):
    WAITING = "WAITING", "Ootab"
    TAKEN = "TAKEN", "Ootab"
    DONE = "DONE", "Avaldatud"
    FAILED = "FAILED", "Ebaõnnestus"


class Fault(models.TextChoices):
    """Why nothing was published. Anything else has no words of its own on the page."""

    PASSPHRASE = "PASSPHRASE", "Vale parool"
    NO_CONTACT = "NO_CONTACT", "GitHub ei vasta"
    LATE = "LATE", "Aeg sai läbi"


class Publication(BaseModel):
    """Who asked to publish which exact release, or to take it back.

    ``sealed`` is the publishing passphrase, encrypted for a key that only root on the host can
    read. It stands here until the host takes it, within a minute, and never again: a constraint
    allows it in no other state, and a trigger lets it only be emptied.
    """

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField()
    not_after = models.DateTimeField()
    kind = models.CharField(max_length=8, choices=Kind.choices)
    sequence = models.PositiveIntegerField()
    #: SHA-256 of the `release.json` for live servers, as the host found it signed.
    fingerprint = models.CharField(max_length=64)
    version = models.CharField(max_length=32)
    urgent = models.BooleanField(default=False)
    sealed = models.TextField(blank=True)

    state = models.CharField(max_length=8, choices=Step.choices, default=Step.WAITING)
    reason = models.CharField(max_length=16, choices=Fault.choices, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "versiooni avaldamine"
        verbose_name_plural = "versiooni avaldamised"
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(state__in=["WAITING", "TAKEN"]),
                name="version_update_one_open_publication",
            ),
            models.CheckConstraint(
                condition=models.Q(sealed="") | models.Q(state="WAITING", kind="PUBLISH"),
                name="version_update_sealed_only_while_waiting",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.version} {self.kind} {self.state}"

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise TypeError("A publication is never deleted.")

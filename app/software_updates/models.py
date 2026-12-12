"""What the host handed over from the update watch (docs/adr/0256)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class WatchReading(models.Model):
    """One hand-over: the update watch's issue as the host monitor read it, and the host's versions.

    The application never calls GitHub itself (docs/adr/0242: the host reads the watch). The daily
    monitor run pipes the public issue it fetched into `manage.py record_update_watch`; a reading
    that could not be understood is kept too, with its reason, so the page says «unreadable»
    instead of showing an older verdict as current. Only the newest `KEEP` rows are kept.
    """

    KEEP = 60

    read_at = models.DateTimeField(default=timezone.now, db_index=True)
    readable = models.BooleanField(default=False)
    problem = models.CharField(max_length=200, blank=True)
    #: The watch's own run date (the issue title's date), not the hand-over's.
    watch_date = models.DateField(null=True, blank=True)
    security = models.PositiveIntegerField(default=0)
    updates = models.PositiveIntegerField(default=0)
    fingerprint = models.CharField(max_length=32, blank=True)
    #: `update-watch-data` as written by tools/update_watch.py (names and versions only).
    data = models.JSONField(default=dict, blank=True)
    #: The host's installed versions, as the monitor saw them: {"unraid": …, "docker": …}.
    host = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("-read_at",)
        verbose_name = "uuenduste lugemine"
        verbose_name_plural = "uuenduste lugemised"

    def __str__(self) -> str:
        return f"{self.read_at:%Y-%m-%d %H:%M} {self.security}/{self.updates}"


class AssessmentSetting(models.Model):
    """The one switch for the model assessment (docs/adr/0256 amendment): off until a verified
    technical administrator turns it on. One row, pk 1, created off by migration 0002."""

    enabled = models.BooleanField(default=False)
    changed_at = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: Set by «Küsi uus hinnang»; the next run assesses even an unchanged reading.
    requested_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "uuenduste hinnangu lüliti"

    def __str__(self) -> str:
        return "sees" if self.enabled else "väljas"


class Assessment(models.Model):
    """One answer of the model about one reading: advice, labelled as such, never acted on."""

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    reading = models.ForeignKey(
        WatchReading, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: The judged findings' fingerprint: a new one makes the next run due.
    fingerprint = models.CharField(max_length=32, blank=True)
    model = models.CharField(max_length=80, blank=True)
    succeeded = models.BooleanField(default=False)
    problem = models.CharField(max_length=200, blank=True)
    #: [{component, verdict, why, changes, risk}], cleaned (`assess.clean_item`).
    items = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "uuenduste hinnang"
        verbose_name_plural = "uuenduste hinnangud"

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {'ok' if self.succeeded else 'failed'}"

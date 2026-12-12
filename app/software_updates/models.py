"""What the host handed over from the update watch (docs/adr/0256)."""

from __future__ import annotations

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

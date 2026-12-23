"""An export asked for on Haldus → Eksport (docs/adr/0268 §10)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models

from app.core.models import BaseModel


class ExportState(models.TextChoices):
    PENDING = "PENDING", "Ootab käivitamist"
    RUNNING = "RUNNING", "Koostamisel"
    READY = "READY", "Valmis"
    FAILED = "FAILED", "Ebaõnnestus"
    #: By a person or after its days: the files are gone, the row stays.
    DELETED = "DELETED", "Kustutatud"


OPEN = (ExportState.PENDING, ExportState.RUNNING)


class ExportRequest(BaseModel):
    """Who asked and why, what came of it, and where the files are until they are deleted."""

    state = models.CharField(
        max_length=16, choices=ExportState.choices, default=ExportState.PENDING
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.CharField(max_length=300)
    requested_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    #: The folder's name under `DATA_EXPORT_ROOT`, never a path.
    folder = models.CharField(max_length=80, blank=True)
    #: The check found everything Juristid holds in the export.
    complete = models.BooleanField(default=False)
    teemad = models.PositiveIntegerField(default=0)
    files = models.PositiveIntegerField(default=0)
    #: What can be downloaded: `[{"name": …, "size": …}]`, in the order it is listed.
    parts = models.JSONField(default=list, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "eksport"
        verbose_name_plural = "ekspordid"
        ordering = ["-requested_at"]
        constraints = [
            # Two at once would read and write everything twice; the second is refused here.
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(state__in=["PENDING", "RUNNING"]),
                name="data_export_one_open_request",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.requested_at:%Y-%m-%d} {self.state}"

    @property
    def size(self) -> int:
        return sum(part["size"] for part in self.parts)

    def part(self, name: str) -> dict[str, Any] | None:
        return next((part for part in self.parts if part["name"] == name), None)

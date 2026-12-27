"""What the background virus check has said about stored content (docs/adr/0270).

Keyed on the content's SHA-256, not on a version: the same bytes attached to two
Teemad are examined once, and a lock covers every copy. Nothing here is written
by a save, an upload or a page; only the `file-scanner` worker and an
administrator's decision write (`app/documents/file_scan.py`).

`DocumentVersion.malware_scan_state` is not this. That column has been dead since
docs/adr/0072, stands at PENDING on every row and must never be read as a queue.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.core.models import BaseModel


class FileScanState(models.TextChoices):
    #: The scanner took the file and broke off; asked again, a bounded number of times.
    WAITING = "WAITING", "Ootab uut katset"
    CLEAN = "CLEAN", "Viirust ei leitud"
    FOUND = "FOUND", "Leiti viirus"
    #: Not examined to the end: a limit, a password, an error. Never called clean.
    UNCHECKED = "UNCHECKED", "Ei saanud kontrollida"


class FileScanDecision(models.TextChoices):
    NONE = "", "Otsustamata"
    #: The finding was a false alarm: the download is open again.
    ALLOWED = "ALLOWED", "Allalaadimine lubatud"
    #: The finding stands: the file stays locked.
    KEPT = "KEPT", "Jääb lukku"
    #: An unchecked file, seen by an administrator. It was never locked.
    SEEN = "SEEN", "Vaadatud"


class FileScan(BaseModel):
    """One examined content."""

    sha256 = models.CharField(max_length=64, unique=True, verbose_name="SHA-256")
    state = models.CharField(max_length=16, choices=FileScanState.choices, verbose_name="tulemus")
    #: The signature's name, or why the file could not be checked. Never file content.
    detail = models.CharField(max_length=200, blank=True, verbose_name="selgitus")
    engine = models.CharField(max_length=120, blank=True, verbose_name="kontrollija")
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="katseid")
    scanned_at = models.DateTimeField(null=True, blank=True, verbose_name="kontrolliti")
    decision = models.CharField(
        max_length=16,
        choices=FileScanDecision.choices,
        blank=True,
        default=FileScanDecision.NONE,
        verbose_name="otsus",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustas",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustati")

    class Meta:
        verbose_name = "viirusekontroll"
        verbose_name_plural = "viirusekontrollid"
        ordering = ["-scanned_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="documents_filescan_sha256_is_hex",
            ),
            # The download lock asks for FOUND: a misspelt one would leave the file open.
            models.CheckConstraint(
                condition=models.Q(state__in=FileScanState.values),
                name="documents_filescan_state_vocabulary",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sha256[:12]} {self.state}"


class FileScannerControl(models.Model):
    """The switch and the worker's mark. One row, pk 1."""

    enabled = models.BooleanField(default=False, verbose_name="sisse lülitatud")
    #: The first time it was switched on. Files stored before this are never examined.
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="alates")
    #: The last time it was switched on: how long a file has waited counts from here at the
    #: earliest, so a pause does not read as a stopped check (`file_scan.health`).
    switched_on_at = models.DateTimeField(null=True, blank=True, verbose_name="sisse lülitati")
    #: The worker's last turn in which the scanner answered.
    last_answer_at = models.DateTimeField(null=True, blank=True, verbose_name="viimati vastas")
    engine = models.CharField(max_length=120, blank=True, verbose_name="kontrollija")
    signatures_at = models.DateTimeField(null=True, blank=True, verbose_name="viirusebaasi seis")

    class Meta:
        verbose_name = "viirusekontrolli lüliti"
        verbose_name_plural = "viirusekontrolli lüliti"

    def __str__(self) -> str:
        return "sees" if self.enabled else "väljas"

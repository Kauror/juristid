"""A file Koda keeps that belongs to no Teema yet (docs/adr/0289).

`Document.matter` stays required: inventing a Teema to hold what nobody has
placed would put a row in the register that no lawyer opened, and in every count
after it. So a loose file holds its own bytes, exactly as an archive letter does
(`OpinionArchiveBinary`, docs/adr/0023), and becomes an ordinary `Document` the
moment somebody ties it to a Teema (`app/documents/loose_files.py`).

`document` says which one. The file is on the list «Failid teemata» while it
names none, or names one that has been taken off its Teema since, so taking the
document off is also what brings the file back.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector, SearchVectorField
from django.db import models
from django.db.models import Q

from app.core.authorization import may_read_business_content, restricted_is_left_out
from app.core.models import BaseModel
from app.documents.enums import ExtractionState


def _vector(config: str) -> Any:
    return SearchVector("search_words", weight="A", config=config) + SearchVector(
        "body", weight="D", config=config
    )


class LooseFileQuerySet(models.QuerySet["LooseFile"]):
    def without_teema(self) -> LooseFileQuerySet:
        return self.filter(Q(document=None) | Q(document__removed_at__isnull=False))

    def on_a_teema(self) -> LooseFileQuerySet:
        return self.filter(document__isnull=False, document__removed_at=None)

    def visible_to(self, user: object | None) -> LooseFileQuerySet:
        """The files this reader may be shown.

        A file with no Teema has nothing to inherit: who reads business content
        reads it (docs/adr/0181). One that stands on a Teema is that Teema's
        document and is read through it. ChatGPT is also refused a file whose
        bytes are a «Piiratud» document somewhere (docs/adr/0282).
        """
        from app.documents.models import Document, DocumentVersion

        if not may_read_business_content(user):
            return self.none()
        readable = Document.objects.visible_to(user)
        rows = self.filter(
            Q(document=None) | Q(document__removed_at__isnull=False) | Q(document__in=readable)
        )
        if restricted_is_left_out():
            hidden = DocumentVersion.objects.filter(document__removed_at=None).exclude(
                document__in=readable
            )
            rows = rows.exclude(sha256__in=hidden.values("sha256"))
        return rows


class LooseFile(BaseModel):
    """One stored file with no Teema. Its bytes never change."""

    sha256 = models.CharField(max_length=64, unique=True, verbose_name="SHA-256")
    size_bytes = models.BigIntegerField(verbose_name="suurus baitides")
    mime_type = models.CharField(max_length=200, verbose_name="MIME tüüp")
    storage_key = models.CharField(max_length=500, unique=True, verbose_name="hoidla võti")

    original_filename = models.CharField(max_length=400, verbose_name="failinimi")
    #: The file's own date where the import's list gave one. Never guessed from
    #: a disk: a download stamps every file with the day it was downloaded.
    document_date = models.DateField(null=True, blank=True, verbose_name="kuupäev")
    #: The folder it came from, as its people knew it: «SharePoint / Eelnõud / 2019».
    source_folder = models.TextField(blank=True, verbose_name="kaust")
    #: The import it arrived with: what `loose_files --undo` takes back.
    batch = models.CharField(max_length=80, db_index=True, verbose_name="import")

    # -- its text, read by the same parsers as every document --------------
    extraction_state = models.CharField(
        max_length=32,
        choices=ExtractionState.choices,
        default=ExtractionState.PENDING,
        db_index=True,
        verbose_name="teksti eraldamine",
    )
    extraction_note = models.CharField(max_length=300, blank=True, verbose_name="märkus")
    #: Paragraphs, separated by a blank line.
    body = models.TextField(blank=True, verbose_name="tekst")
    #: The name and the folder as words: «KMS_eelnõu-2019.docx» is one word to
    #: the search configuration, and three to a person.
    search_words = models.TextField(blank=True, editable=False, verbose_name="otsingusõnad")
    #: Computed by the database, so they cannot fall behind the columns they read.
    search_estonian = models.GeneratedField(
        expression=_vector("estonian"), output_field=SearchVectorField(), db_persist=True
    )
    search_simple = models.GeneratedField(
        expression=_vector("simple"), output_field=SearchVectorField(), db_persist=True
    )

    # -- the Teema, once somebody knows it ---------------------------------
    document = models.ForeignKey(
        "documents.Document",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loose_files",
        verbose_name="dokument teemal",
    )
    tied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="siduja",
    )
    tied_at = models.DateTimeField(null=True, blank=True, verbose_name="seotud")

    objects = LooseFileQuerySet.as_manager()

    class Meta:
        verbose_name = "fail teemata"
        verbose_name_plural = "failid teemata"
        ordering = [models.F("document_date").desc(nulls_last=True), "original_filename", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="documents_loosefile_sha256_is_hex",
            ),
            models.CheckConstraint(
                condition=Q(size_bytes__gt=0), name="documents_loosefile_not_empty"
            ),
            models.CheckConstraint(
                condition=Q(extraction_state__in=ExtractionState.values),
                name="documents_loosefile_extraction_vocabulary",
            ),
        ]
        indexes = [
            GinIndex(fields=["search_estonian"], name="documents_loose_est_gin"),
            GinIndex(fields=["search_simple"], name="documents_loose_simple_gin"),
        ]

    def __str__(self) -> str:
        return self.original_filename

    @property
    def is_on_a_teema(self) -> bool:
        return self.document is not None and self.document.removed_at is None

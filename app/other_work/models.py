"""What a «Muud tööd» page holds beside its `Matter` row (docs/adr/0290).

The page itself is a `Matter` with `is_other_work`, so its files, search row, permissions,
history and deletion are the ones a Teema has. Its content is these three tables and never
the Teema's own: an `Entry` here would reach the chronology, the statistics and the
activity feeds that read entries.
"""

from __future__ import annotations

from django.db import models
from django.db.models.functions import Lower

from app.core.models import BaseModel

#: What a page of this kind is called where a Teema and it stand in one list.
OTHER_WORK_LABEL = "Muud tööd"

YEAR_LABEL_MAX_LENGTH = 20
ROW_TEXT_MAX_LENGTH = 1000


class OtherWorkYear(BaseModel):
    """One round of a page. A name, not a date: the survey of autumn 2026 is «2027»."""

    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="other_work_years"
    )
    label = models.CharField(max_length=YEAR_LABEL_MAX_LENGTH, verbose_name="aasta")

    class Meta:
        verbose_name = "muu töö aasta"
        verbose_name_plural = "muu töö aastad"
        ordering = ["-label"]
        constraints = [
            models.UniqueConstraint("matter", Lower("label"), name="other_work_one_year_per_label"),
            models.CheckConstraint(
                condition=~models.Q(label=""), name="other_work_year_label_required"
            ),
        ]

    def __str__(self) -> str:
        return self.label


class OtherWorkRow(BaseModel):
    """A day, what was done, a link and the files. No year means «Kõik aastad»."""

    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="other_work_rows"
    )
    #: PROTECT: a year goes only when it is empty (`services.remove_year`). Deleting the
    #: page takes both, rows first.
    year = models.ForeignKey(
        OtherWorkYear,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="rows",
        verbose_name="aasta",
    )
    happened_on = models.DateField(null=True, blank=True, verbose_name="kuupäev")
    text = models.TextField(blank=True, verbose_name="mida tehti")
    url = models.URLField(max_length=1000, blank=True, verbose_name="link")

    class Meta:
        verbose_name = "muu töö rida"
        verbose_name_plural = "muu töö read"
        # Newest first; of one day, the one written last. An undated row stands last.
        ordering = [models.F("happened_on").desc(nulls_last=True), "-created_at", "-id"]

    def __str__(self) -> str:
        return self.text[:80] or str(self.pk)


class OtherWorkFile(BaseModel):
    """Which row a `Document` of the page stands on. A document stands on one."""

    row = models.ForeignKey(OtherWorkRow, on_delete=models.CASCADE, related_name="files")
    document = models.OneToOneField(
        "documents.Document", on_delete=models.CASCADE, related_name="other_work_file"
    )

    class Meta:
        verbose_name = "muu töö fail"
        verbose_name_plural = "muu töö failid"
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.row_id} · {self.document_id}"

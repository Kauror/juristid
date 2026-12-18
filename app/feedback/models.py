"""One table: a comment left on a page, at a spot (docs/adr/0263).

A comment remembers where it was left — the page's route (``page_type``, the
grouping key: every Teema page shares one), its address, the element and any
selected text — who left it and when, and a PNG of the area. Status is OPEN
until somebody marks it FIXED or WONT_FIX, with a note of what was done.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.core.models import BaseModel

BODY_MAX = 4000
PATH_MAX = 2000
TITLE_MAX = 300
SELECTOR_MAX = 1000
ELEMENT_TEXT_MAX = 200
SELECTED_TEXT_MAX = 2000
AROUND_MAX = 60
NOTE_MAX = 2000
ROUTE_MAX = 100
#: A screenshot larger than this is not kept (the comment still is).
SCREENSHOT_MAX_BYTES = 1_500_000


class FeedbackStatus(models.TextChoices):
    OPEN = "OPEN", "Avatud"
    FIXED = "FIXED", "Parandatud"
    WONT_FIX = "WONT_FIX", "Ei paranda"


class PageComment(BaseModel):
    number = models.PositiveIntegerField(unique=True, editable=False, verbose_name="number")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="autor",
    )
    #: The route that drew the page, «matters:matter_documents»; the grouping key.
    page_type = models.CharField(max_length=ROUTE_MAX, db_index=True, verbose_name="lehe tüüp")
    #: The family of shared pages it belongs to («teema» for every Teema tab), or the route.
    page_family = models.CharField(max_length=ROUTE_MAX, verbose_name="lehe rühm")
    path = models.CharField(max_length=PATH_MAX, verbose_name="aadress")
    page_title = models.CharField(max_length=TITLE_MAX, blank=True, verbose_name="lehe pealkiri")
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="teema",
    )
    selector = models.CharField(max_length=SELECTOR_MAX, blank=True, verbose_name="element")
    element_text = models.CharField(
        max_length=ELEMENT_TEXT_MAX, blank=True, verbose_name="elemendi tekst"
    )
    context_heading = models.CharField(max_length=TITLE_MAX, blank=True, verbose_name="pealkiri")
    selected_text = models.TextField(blank=True, verbose_name="valitud tekst")
    selection_before = models.CharField(max_length=AROUND_MAX, blank=True)
    selection_after = models.CharField(max_length=AROUND_MAX, blank=True)
    #: Where on the element the click was, as fractions 0..1 of its box (for the marker).
    offset_x = models.FloatField(default=0.0)
    offset_y = models.FloatField(default=0.0)
    body = models.TextField(verbose_name="kommentaar")
    screenshot = models.BinaryField(null=True, blank=True, editable=False)
    client = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16,
        choices=FeedbackStatus.choices,
        default=FeedbackStatus.OPEN,
        verbose_name="olek",
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="lahendas",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, verbose_name="märkus")

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "tagasiside"
        verbose_name_plural = "tagasiside"
        indexes = [
            models.Index(fields=["page_family", "status"], name="feedback_family_status"),
            models.Index(fields=["path"], name="feedback_path"),
            models.Index(fields=["status", "created_at"], name="feedback_status_created"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=FeedbackStatus.values), name="feedback_status"
            ),
            models.CheckConstraint(condition=~models.Q(body=""), name="feedback_body_not_empty"),
        ]

    def __str__(self) -> str:
        return self.code

    @property
    def code(self) -> str:
        return f"TS-{self.number:04d}"

    @property
    def has_screenshot(self) -> bool:
        return self.screenshot is not None and len(self.screenshot) > 0

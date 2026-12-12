"""The helpers' switches and their change log (docs/adr/0255 §1–§2)."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.ai_helpers.enums import Helper
from app.core.models import BaseModel

#: What one run may take at most, and what a new switch starts with.
BATCH_DEFAULT = 20
BATCH_MAX = 200
#: Helper 3 ranges over picked bills only, and over few of them.
BILLS_MAX = 5


class HelperSwitch(BaseModel):
    """One helper: whether it runs, and over what.

    Created off by the migration, one row per `Helper`, and changed only on
    Haldus → «AI abilised» by a verified technical administrator.
    """

    helper = models.CharField(
        max_length=16, choices=Helper.choices, unique=True, verbose_name="abiline"
    )
    enabled = models.BooleanField(default=False, verbose_name="sees")
    #: Only these Teemad when any are listed; none listed means every eligible Teema.
    matters = models.ManyToManyField(
        "matters.Matter", blank=True, related_name="+", verbose_name="ainult need teemad"
    )
    #: Only Teemad whose vastutaja is one of these, when any are listed.
    owners = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="+", verbose_name="ainult nende teemad"
    )
    #: `BILL_CHANGES` only: the picked bills (at most `BILLS_MAX`). Empty runs nothing.
    bills = models.ManyToManyField(
        "riigikogu.Bill", blank=True, related_name="+", verbose_name="eelnõud"
    )
    batch_size = models.PositiveSmallIntegerField(default=BATCH_DEFAULT, verbose_name="partii")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="muutis",
    )

    class Meta:
        verbose_name = "AI abilise lüliti"
        verbose_name_plural = "AI abiliste lülitid"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(helper__in=Helper.values), name="ai_helpers_switch_helper"
            ),
            models.CheckConstraint(
                condition=models.Q(batch_size__gte=1, batch_size__lte=BATCH_MAX),
                name="ai_helpers_switch_batch",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.helper} {'sees' if self.enabled else 'väljas'}"


class HelperSwitchChange(BaseModel):
    """Who changed a switch, when, and from what to what. Written once, never edited."""

    switch = models.ForeignKey(
        HelperSwitch, on_delete=models.CASCADE, related_name="changes", verbose_name="lüliti"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="muutja",
    )
    before = models.JSONField(default=dict, blank=True, verbose_name="enne")
    after = models.JSONField(default=dict, blank=True, verbose_name="pärast")

    class Meta:
        verbose_name = "AI abilise lüliti muudatus"
        verbose_name_plural = "AI abiliste lülitite muudatused"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.switch_id} {self.created_at:%Y-%m-%d %H:%M}"

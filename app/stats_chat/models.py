"""The module's three tables (docs/adr/0260 §3, §5).

`ChatSettings` (one row) says who may ask and the limits; `ChatSettingsChange` logs every
change to it; `Question` is one question, its tool calls and its answer card, kept
`RETENTION_DAYS` and then deleted. Nothing here is read outside the module.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models

from app.core.models import BaseModel
from app.stats_chat.enums import Audience, Feedback, QuestionStatus

#: The owner's decisions of 15.12.2026: 30 € a month, history kept 90 days.
MONTHLY_CAP_DEFAULT = Decimal("30.00")
DAILY_LIMIT_DEFAULT = 30
DAILY_LIMIT_MAX = 200
RETENTION_DAYS = 90
QUESTION_MAX = 1000
NOTE_MAX = 1000


class ChatSettings(BaseModel):
    """Who may ask and how much: the single row, created by the migration with nobody allowed."""

    audience = models.CharField(
        max_length=16, choices=Audience.choices, default=Audience.NOBODY, verbose_name="kes küsib"
    )
    #: Who may ask under LISTED, and who besides the head under HEAD.
    people = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="+", verbose_name="valitud inimesed"
    )
    daily_limit = models.PositiveSmallIntegerField(
        default=DAILY_LIMIT_DEFAULT, verbose_name="küsimusi päevas inimese kohta"
    )
    monthly_cap_eur = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=MONTHLY_CAP_DEFAULT,
        verbose_name="kuu kulupiir (€)",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="muutis",
    )

    class Meta:
        verbose_name = "«Küsi andmetelt» seaded"
        verbose_name_plural = "«Küsi andmetelt» seaded"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(audience__in=Audience.values), name="stats_chat_audience"
            ),
            models.CheckConstraint(
                condition=models.Q(daily_limit__gte=1, daily_limit__lte=DAILY_LIMIT_MAX),
                name="stats_chat_daily_limit",
            ),
            models.CheckConstraint(
                condition=models.Q(monthly_cap_eur__gt=0), name="stats_chat_monthly_cap"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.audience} · {self.monthly_cap_eur} €"


class ChatSettingsChange(BaseModel):
    """Who changed the settings, when, from what to what. Written once."""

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
        verbose_name = "«Küsi andmetelt» seadete muudatus"
        verbose_name_plural = "«Küsi andmetelt» seadete muudatused"
        ordering = ["-created_at"]


class Question(BaseModel):
    """One question and what became of it.

    ``steps`` holds each tool call: the tool, the arguments the model chose, the outcome
    and the result as the tool returned it (so the card can be drawn again from history),
    but never the text of a fetched source (`reading.kept`);
    ``card`` the answer as the page shows it. Both go with the row after `RETENTION_DAYS`.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="küsija",
    )
    #: The questions of one conversation share it; a follow-up sees the earlier answers.
    conversation = models.UUIDField(db_index=True, verbose_name="vestlus")
    turn = models.PositiveSmallIntegerField(default=1, verbose_name="järjekord")
    text = models.CharField(max_length=QUESTION_MAX, verbose_name="küsimus")
    status = models.CharField(
        max_length=16,
        choices=QuestionStatus.choices,
        default=QuestionStatus.RUNNING,
        db_index=True,
        verbose_name="olek",
    )
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="lõpetatud")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    rounds = models.PositiveSmallIntegerField(default=0, verbose_name="mudelipäringuid")
    steps = models.JSONField(default=list, blank=True, verbose_name="tööriistakutsed")
    card = models.JSONField(default=dict, blank=True, verbose_name="vastus")
    #: Why it failed or was refused, from a fixed vocabulary: never a provider's message.
    reason = models.CharField(max_length=200, blank=True, verbose_name="põhjus")
    #: Numbers in the answer's sentence that no tool result contains.
    unverified = models.JSONField(default=list, blank=True, verbose_name="kontrollimata arvud")
    feedback = models.CharField(
        max_length=8, choices=Feedback.choices, blank=True, verbose_name="tagasiside"
    )
    feedback_note = models.CharField(max_length=NOTE_MAX, blank=True, verbose_name="märkus")
    feedback_at = models.DateTimeField(null=True, blank=True, verbose_name="tagasiside aeg")

    class Meta:
        verbose_name = "küsimus andmetelt"
        verbose_name_plural = "küsimused andmetelt"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "created_at"], name="stats_chat_user_day")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=QuestionStatus.values), name="stats_chat_status"
            ),
            models.CheckConstraint(
                condition=models.Q(feedback__in=[*Feedback.values, ""]),
                name="stats_chat_feedback",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.status} {self.created_at:%Y-%m-%d %H:%M}"

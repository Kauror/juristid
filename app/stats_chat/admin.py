"""Changing who may ask and the limits; what the Haldus page shows (docs/adr/0260 §2, §4–§5)."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction

from app.core.errors import DomainError
from app.stats_chat import access, limits
from app.stats_chat.enums import Audience, Feedback, QuestionStatus
from app.stats_chat.models import (
    DAILY_LIMIT_MAX,
    ChatSettings,
    ChatSettingsChange,
    Question,
)

CAP_MAX = Decimal("1000")
BAD_AUDIENCE = "Tundmatu valik: kes küsib."
BAD_DAILY = f"Küsimusi päevas peab olema 1 kuni {DAILY_LIMIT_MAX}."
BAD_CAP = f"Kuu kulupiir peab olema üle 0 ja kuni {CAP_MAX} €."


def snapshot(row: ChatSettings) -> dict[str, Any]:
    return {
        "audience": row.audience,
        "people": sorted(str(pk) for pk in row.people.values_list("pk", flat=True))
        if row.pk
        else [],
        "daily_limit": int(row.daily_limit),
        "monthly_cap_eur": str(row.monthly_cap_eur),
    }


def parse_cap(text: str) -> Decimal:
    try:
        value = Decimal(str(text or "").strip().replace(",", "."))
    except InvalidOperation as error:
        raise DomainError(BAD_CAP) from error
    if not Decimal("0") < value <= CAP_MAX:
        raise DomainError(BAD_CAP)
    return value.quantize(Decimal("0.01"))


@transaction.atomic
def update(
    *,
    audience: str,
    people: Iterable[Any],
    daily_limit: int,
    monthly_cap_eur: Decimal,
    actor: Any,
) -> ChatSettings:
    """Set the settings; one change row when anything differs."""
    if audience not in Audience.values:
        raise DomainError(BAD_AUDIENCE)
    if not 1 <= int(daily_limit) <= DAILY_LIMIT_MAX:
        raise DomainError(BAD_DAILY)
    if not Decimal("0") < monthly_cap_eur <= CAP_MAX:
        raise DomainError(BAD_CAP)
    row = ChatSettings.objects.select_for_update().order_by("created_at").first()
    if row is None:
        row = ChatSettings.objects.create()
    before = snapshot(row)
    row.audience = audience
    row.daily_limit = int(daily_limit)
    row.monthly_cap_eur = monthly_cap_eur
    row.updated_by = actor
    row.save()
    row.people.set(list(people))
    after = snapshot(row)
    if after != before:
        ChatSettingsChange.objects.create(actor=actor, before=before, after=after)
    return row


def overview() -> dict[str, Any]:
    """The Haldus page's figures: the key, this month's spend against the cap, the questions."""
    row = access.current_settings()
    spend = limits.month_spend()
    questions = list(Question.objects.select_related("user").order_by("-created_at")[:50])
    return {
        "settings": row,
        "people_ids": {str(pk) for pk in row.people.values_list("pk", flat=True)}
        if row.pk
        else set(),
        "key_set": bool(access.model_key()),
        "spend": spend,
        "questions": questions,
        "total": Question.objects.count(),
        "answered": Question.objects.filter(status=QuestionStatus.ANSWERED).count(),
        "wrong": Question.objects.filter(feedback=Feedback.WRONG).count(),
        "useful": Question.objects.filter(feedback=Feedback.USEFUL).count(),
        "changes": list(ChatSettingsChange.objects.select_related("actor")[:5]),
    }

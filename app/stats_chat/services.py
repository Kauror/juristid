"""Asking, recording and forgetting questions (docs/adr/0260 §3–§5)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.core.errors import DomainError
from app.stats_chat import access, limits, loop
from app.stats_chat.enums import Feedback, QuestionStatus
from app.stats_chat.models import (
    NOTE_MAX,
    QUESTION_MAX,
    RETENTION_DAYS,
    ChatSettings,
    Question,
)

EMPTY = "Kirjuta küsimus."
TOO_LONG = f"Küsimus võib olla kuni {QUESTION_MAX} märki."
#: Turns in one conversation; after that a new conversation starts.
MAX_TURNS = 5
FAILED_TEXT = "Vastust ei õnnestunud koostada. Proovi uuesti või sõnasta küsimus teisiti."


def forget_old(now: dt.datetime | None = None) -> int:
    """Delete questions older than `RETENTION_DAYS`; run before each new question."""
    cutoff = (now or timezone.now()) - dt.timedelta(days=RETENTION_DAYS)
    deleted, _ = Question.objects.filter(created_at__lt=cutoff).delete()
    return deleted


def conversation_of(user: Any, conversation: Any) -> list[Question]:
    """This person's questions in one conversation, oldest first; [] for anybody else's."""
    if not conversation:
        return []
    try:
        key = uuid.UUID(str(conversation))
    except ValueError:
        return []
    return list(Question.objects.filter(user=user, conversation=key).order_by("turn"))


def ask(user: Any, text: str, conversation: Any = None, **loop_options: Any) -> Question:
    """Store the question, check the limits, run it, store the answer. Returns the row."""
    access.require_ask(user)
    text = " ".join((text or "").split())
    if not text:
        raise DomainError(EMPTY)
    if len(text) > QUESTION_MAX:
        raise DomainError(TOO_LONG)
    forget_old()
    earlier = conversation_of(user, conversation)
    if not earlier or len(earlier) >= MAX_TURNS:
        key, turn, earlier = uuid.uuid4(), 1, []
    else:
        key, turn = earlier[0].conversation, earlier[-1].turn + 1
    with transaction.atomic():
        # The limits are read and the question is stored under one lock, so of two sent at
        # the same instant the second sees the first. The model is asked after the commit.
        list(ChatSettings.objects.select_for_update().order_by("created_at")[:1])
        why = limits.refusal(user, access.current_settings())
        if why:
            return Question.objects.create(
                user=user,
                conversation=key,
                turn=turn,
                text=text,
                status=QuestionStatus.REFUSED,
                reason=why,
                finished_at=timezone.now(),
            )
        question = Question.objects.create(user=user, conversation=key, turn=turn, text=text)
    try:
        found = loop.ask(
            user,
            text,
            run_ref=str(question.pk),
            earlier=[(q.text, str((q.card or {}).get("answer") or "")) for q in earlier],
            **loop_options,
        )
    except Exception:
        question.status = QuestionStatus.FAILED
        question.reason = loop.REQUEST_FAILED
        question.finished_at = timezone.now()
        question.save(update_fields=["status", "reason", "finished_at", "updated_at"])
        raise
    question.status = {
        "answered": QuestionStatus.ANSWERED,
        "cannot": QuestionStatus.CANNOT,
    }.get(found.status, QuestionStatus.FAILED)
    question.card = found.card
    question.steps = found.steps
    question.rounds = found.rounds
    question.model = found.model[:80]
    question.reason = found.reason
    question.unverified = found.unverified
    question.finished_at = timezone.now()
    question.save(
        update_fields=[
            "status",
            "card",
            "steps",
            "rounds",
            "model",
            "reason",
            "unverified",
            "finished_at",
            "updated_at",
        ]
    )
    return question


def give_feedback(user: Any, question_id: Any, verdict: str, note: str = "") -> Question:
    """The person's own verdict on their own answer; anybody else's question is not found."""
    access.require_ask(user)
    if verdict not in Feedback.values:
        raise DomainError("Tundmatu tagasiside.")
    question = Question.objects.filter(pk=question_id, user=user).first()
    if question is None:
        raise DomainError("Küsimust ei leitud.")
    question.feedback = verdict
    question.feedback_note = " ".join((note or "").split())[:NOTE_MAX]
    question.feedback_at = timezone.now()
    question.save(update_fields=["feedback", "feedback_note", "feedback_at", "updated_at"])
    return question

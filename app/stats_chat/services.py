"""Asking, recording and forgetting questions (docs/adr/0260 §3–§5)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.core.errors import DomainError
from app.stats_chat import access, deleted_teema, limits, loop, sources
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
    """Store the question and answer it before returning. The page uses `background.start`."""
    question = begin(user, text, conversation)
    if question.status == QuestionStatus.RUNNING:
        answer(question, **loop_options)
    return question


def begin(user: Any, text: str, conversation: Any = None) -> Question:
    """Check the limits and store the question: RUNNING, or REFUSED with the reason."""
    access.require_ask(user)
    text = " ".join((text or "").split())
    if not text:
        raise DomainError(EMPTY)
    if len(text) > QUESTION_MAX:
        raise DomainError(TOO_LONG)
    forget_old()
    settle_broken()
    earlier = conversation_of(user, conversation)
    if not earlier or len(earlier) >= MAX_TURNS:
        key, turn = uuid.uuid4(), 1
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
        return Question.objects.create(user=user, conversation=key, turn=turn, text=text)


def settle_broken(now: dt.datetime | None = None) -> int:
    """Close questions whose process ended before the answer (a restart, a release)."""
    moment = now or timezone.now()
    return Question.objects.filter(
        status=QuestionStatus.RUNNING, created_at__lt=moment - limits.RUNNING_STALE
    ).update(
        status=QuestionStatus.FAILED,
        reason=loop.BROKEN_OFF,
        finished_at=moment,
        updated_at=moment,
    )


def answer(question: Question, **loop_options: Any) -> None:
    """Run a stored question and store what became of it."""
    earlier = Question.objects.filter(
        user=question.user, conversation=question.conversation, turn__lt=question.turn
    ).order_by("turn")
    reader = sources.Reader(question.user)
    try:
        found = loop.ask(
            question.user,
            question.text,
            run_ref=str(question.pk),
            # As the person may see them now: a closed source's sentence is not sent again.
            earlier=[
                (q.text, str(sources.shown(q.card, reader).get("answer") or "")) for q in earlier
            ],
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
    with transaction.atomic():
        # A Teema deleted for good while the answer was made is not in it (`deleted_teema`).
        deleted_teema.clear_deleted(question)
        question.save(
            update_fields=[
                "status",
                "text",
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

"""Answering off the request (docs/adr/0260, amendment 27.12.2026).

Nobody waits behind the program: the press stores the question and the page is back at once,
while a thread makes the answer. The question's own row is the state, so any web process can
draw it, and a thread lost with its process is closed by `services.settle_broken`.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from django.conf import settings
from django.db import connection, transaction

from app.audit import provenance
from app.core import failures
from app.stats_chat import services
from app.stats_chat.enums import QuestionStatus
from app.stats_chat.models import Question

logger = logging.getLogger(__name__)

THREAD = "juristid-stats-chat"


def start(user: Any, text: str, conversation: Any, request: Any) -> Question:
    """Store the question and start its answer; a refused one is returned as it is."""
    question = services.begin(user, text, conversation)
    if question.status != QuestionStatus.RUNNING:
        return question
    if not getattr(settings, "STATS_CHAT_IN_BACKGROUND", True):
        services.answer(question)
        return question
    correlation = provenance.current_correlation_id()
    transaction.on_commit(
        lambda: threading.Thread(
            target=_off_the_request,
            args=(question, request, correlation),
            name=THREAD,
            daemon=True,
        ).start()
    )
    return question


def _off_the_request(question: Question, request: Any, correlation: Any) -> None:
    """The answer is still the press's work: what it reads and writes is recorded as the
    request's, under its correlation id, as when it was made inside the request."""
    try:
        with (
            provenance.request_context(request),
            provenance.correlated(correlation),
            failures.off_the_request(request),
        ):
            services.answer(question)
    except Exception as error:
        # `services.answer` has stored the failure; the type alone is logged, never a message.
        logger.error("stats chat: answering broke off: %s", type(error).__name__)
    finally:
        connection.close()

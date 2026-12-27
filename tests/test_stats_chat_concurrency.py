"""«Küsi andmetelt»: questions sent at the same instant cannot pass the limits together
(docs/adr/0260, amendment 25.12.2026). The model is never reached: the loop is a stand-in."""

from __future__ import annotations

import threading
import time
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection

from app.stats_chat import access, limits, loop, services
from app.stats_chat.enums import Audience, QuestionStatus
from app.stats_chat.models import ChatSettings, Question
from tests import factories

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def _ask_together(monkeypatch: Any, settings: Any, people: list[Any]) -> list[str]:
    """Every person's question at one instant; the reasons they were refused ("" = let through)."""
    settings.STATS_CHAT_ENABLED = True
    monkeypatch.setattr(access, "model_key", lambda: "test-key-not-real")
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    ChatSettings.objects.update(audience=Audience.EVERYONE)
    done = threading.Event()

    def answer(*_: Any, **__: Any) -> loop.Outcome:
        done.wait(30)  # every let-through question is still running while the others ask
        return loop.Outcome(status="answered", card={"answer": "Vastus."})

    monkeypatch.setattr(loop, "ask", answer)
    real = limits.refusal

    def slow_refusal(*arguments: Any) -> str:
        why = real(*arguments)
        time.sleep(0.05)  # the gap between the check and the row, made wide
        return why

    monkeypatch.setattr(limits, "refusal", slow_refusal)
    start = threading.Barrier(len(people))
    errors: list[BaseException] = []

    def work(person: Any) -> None:
        try:
            start.wait(30)
            services.ask(person, "Mitu teemat on?")
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=work, args=(person,)) for person in people]
    for thread in threads:
        thread.start()
    until = time.monotonic() + 30
    while Question.objects.count() < len(people) and not errors and time.monotonic() < until:
        time.sleep(0.05)
    done.set()
    for thread in threads:
        thread.join(30)
    assert errors == []
    assert not Question.objects.filter(status=QuestionStatus.RUNNING).exists()
    return sorted(Question.objects.values_list("reason", flat=True))


def test_seven_people_at_once_and_five_are_let_through(monkeypatch, settings):
    people = [factories.UserFactory() for _ in range(7)]
    said = _ask_together(monkeypatch, settings, people)
    assert said == [""] * 5 + [limits.BUSY] * 2


def test_one_person_twice_at_once_and_one_is_let_through(monkeypatch, settings):
    person = factories.UserFactory()
    assert _ask_together(monkeypatch, settings, [person, person]) == ["", limits.ALREADY_RUNNING]

"""«Küsi andmetelt»: the answer is made off the request (docs/adr/0260, amendment 27.12.2026).

The model is never reached: the loop is a stand-in that waits until the test lets it go."""

from __future__ import annotations

import datetime as dt
import threading
import time
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from app.accounts import shared_gate
from app.accounts.services import grant_break_glass
from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.audit.provenance import current_correlation_id
from app.matters.models import Matter
from app.stats_chat import access, background, limits, loop, services
from app.stats_chat.enums import Audience, QuestionStatus
from app.stats_chat.models import ChatSettings, Question
from tests import factories
from tests.gate import apply_shared_gate

LIVE = pytest.mark.django_db(transaction=True, serialized_rollback=True)
WAITING = "Koostan vastust"
FORM = "data-kusi-form"


@pytest.fixture
def asker(client, settings, monkeypatch):
    settings.STATS_CHAT_ENABLED = True
    monkeypatch.setattr(access, "model_key", lambda: "test-key-not-real")
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    ChatSettings.objects.update(audience=Audience.EVERYONE)
    user = factories.UserFactory()
    client.force_login(user)
    return user


def _ended() -> None:
    for thread in threading.enumerate():
        if thread.name == background.THREAD:
            thread.join(timeout=30)
            assert not thread.is_alive()


def _sessions() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        return int(cursor.fetchone()[0])


def _state(client: Any, question: Question) -> Any:
    return client.get(reverse("stats_chat:state", kwargs={"pk": question.pk}))


@LIVE
def test_the_page_is_back_before_the_answer_and_the_answer_comes_to_it(
    client, asker, settings, monkeypatch
):
    settings.STATS_CHAT_IN_BACKGROUND = True
    go = threading.Event()

    def slow(*_: Any, **__: Any) -> loop.Outcome:
        assert go.wait(30)
        return loop.Outcome(status="answered", card={"answer": "Vastus tuli."})

    monkeypatch.setattr(loop, "ask", slow)
    before = _sessions()
    try:
        page = client.post(
            reverse("stats_chat:ask_post"), {"kysimus": "Mis seis on?"}, follow=True
        ).content.decode()
        question = Question.objects.get()
        assert question.status == QuestionStatus.RUNNING
        assert "Mis seis on?" in page and WAITING in page and FORM not in page
        assert reverse("stats_chat:state", kwargs={"pk": question.pk}) in page
        waiting = _state(client, question)
        assert waiting.status_code == 204 and not waiting.content
    finally:
        go.set()
        _ended()
    done = _state(client, question).content.decode()
    assert "Vastus tuli." in done and WAITING not in done
    assert FORM in done and 'hx-swap-oob="true"' in done
    # Whoever left the page finds the same answer in the conversation.
    later = client.get(reverse("stats_chat:ask"), {"vestlus": str(question.conversation)})
    assert "Vastus tuli." in later.content.decode()
    for _ in range(50):  # a closed session leaves the server's list a moment later
        if _sessions() == before:
            break
        time.sleep(0.1)
    assert _sessions() == before


@LIVE
def test_an_answer_that_breaks_off_is_stored_as_failed(
    client, asker, settings, monkeypatch, caplog
):
    settings.STATS_CHAT_IN_BACKGROUND = True

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("BODY-TEXT")

    monkeypatch.setattr(loop, "ask", broken)
    client.post(reverse("stats_chat:ask_post"), {"kysimus": "Mis seis on?"})
    _ended()
    question = Question.objects.get()
    assert question.status == QuestionStatus.FAILED and question.finished_at
    assert services.FAILED_TEXT in _state(client, question).content.decode()
    assert "RuntimeError" in caplog.text and "BODY-TEXT" not in caplog.text


@pytest.mark.django_db
def test_a_question_whose_process_died_does_not_wait_for_ever(client, asker):
    conversation = "00000000-0000-0000-0000-000000000001"
    question = Question.objects.create(user=asker, conversation=conversation, text="x")
    assert _state(client, question).status_code == 204
    died = timezone.now() - limits.RUNNING_STALE - dt.timedelta(seconds=1)
    Question.objects.filter(pk=question.pk).update(created_at=died)
    page = _state(client, question).content.decode()
    assert services.FAILED_TEXT in page and FORM in page
    question.refresh_from_db()
    assert (question.status, question.reason) == (QuestionStatus.FAILED, loop.BROKEN_OFF)


def test_a_question_is_given_up_only_after_the_longest_answer():
    assert limits.RUNNING_STALE.total_seconds() >= 2 * loop.DEADLINE_SECONDS


@pytest.mark.django_db
def test_the_state_is_the_askers_own(client, asker):
    other = Question.objects.create(
        user=factories.UserFactory(),
        conversation="00000000-0000-0000-0000-000000000002",
        text="x",
    )
    assert _state(client, other).status_code == 404


@pytest.mark.django_db
def test_a_follow_up_is_told_the_earlier_answers(asker, monkeypatch):
    seen: list[Any] = []

    def answered(*_: Any, earlier: Any, **__: Any) -> loop.Outcome:
        seen.append(earlier)
        return loop.Outcome(status="answered", card={"answer": "Seitse."})

    monkeypatch.setattr(loop, "ask", answered)
    first = services.ask(asker, "Mitu?")
    services.ask(asker, "Ja mullu?", first.conversation)
    assert seen == [[], [("Mitu?", "Seitse.")]]


@LIVE
def test_a_read_through_an_emergency_grant_is_recorded_as_the_requests(
    client, asker, settings, monkeypatch
):
    settings.STATS_CHAT_IN_BACKGROUND = True
    admin = factories.AdministratorFactory()
    grant = grant_break_glass(
        user=admin,
        granted_by=factories.DepartmentHeadFactory(),
        reason="Katse",
        duration=dt.timedelta(hours=1),
    )
    matter = factories.MatterFactory()
    correlation: list[Any] = []

    def reads(user: Any, *_: Any, **__: Any) -> loop.Outcome:
        for _again in range(2):
            assert Matter.objects.visible_to(user).filter(pk=matter.pk).exists()
        correlation.append(current_correlation_id())
        return loop.Outcome(status="answered", card={"answer": "Loetud."})

    monkeypatch.setattr(loop, "ask", reads)
    client.force_login(admin)
    client.post(reverse("stats_chat:ask_post"), {"kysimus": "Mis seis on?"})
    _ended()
    assert Question.objects.get().status == QuestionStatus.ANSWERED
    (used,) = SecurityAuditEvent.objects.filter(event_type=SecurityEventType.BREAK_GLASS_USED)
    assert used.actor_id == admin.pk and used.subject_id == grant.pk
    assert used.detail["route"] == "stats_chat:ask_post"
    assert used.correlation_id == correlation[0] is not None


@pytest.mark.django_db
def test_the_waiting_card_does_not_keep_the_session_alive(client, asker, settings):
    apply_shared_gate(settings, "seda-parooli-ei-ole-kusagil-mujal")
    client.post(reverse("accounts:shared_gate"), {"password": "seda-parooli-ei-ole-kusagil-mujal"})
    client.force_login(asker)
    session = client.session
    earlier = (timezone.now() - dt.timedelta(hours=1)).isoformat()
    session[shared_gate.GATE_LAST_SEEN] = earlier
    session.save()
    question = Question.objects.create(
        user=asker, conversation="00000000-0000-0000-0000-000000000003", text="x"
    )
    assert _state(client, question).status_code == 204
    assert client.session.get(shared_gate.GATE_LAST_SEEN) == earlier
    client.get(reverse("stats_chat:ask"))
    assert client.session.get(shared_gate.GATE_LAST_SEEN) != earlier

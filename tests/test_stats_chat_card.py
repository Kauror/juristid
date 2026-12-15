"""«Küsi andmetelt» on the page (docs/adr/0260 §2–§5): the card, its picture and CSV, the
feedback, the tab on Statistika and the Haldus page.

Questions are stored rows here; the model loop has its own tests (tests/test_stats_chat.py).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from django.urls import reverse

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.stats_chat import access, chart, limits
from app.stats_chat.enums import Audience, Feedback, QuestionStatus
from app.stats_chat.models import ChatSettings, ChatSettingsChange, Question
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

TABLE = {
    "call": 1,
    "path": "rows",
    "title": "Teemad aastate kaupa",
    "keys": ["year", "count"],
    "headers": ["Aasta", "Teemasid"],
    "rows": [[2024, 12], [2025, 30], [2026, 7]],
    "chart": "bar",
    "chart_x": "year",
    "chart_y": ["count"],
    "truncated": False,
}


@pytest.fixture
def on(settings, monkeypatch, tmp_path):
    settings.STATS_CHAT_ENABLED = True
    key_file = tmp_path / "register-watch.env"
    key_file.write_text("ANTHROPIC_API_KEY=test-key-not-real\n")
    settings.STATS_CHAT_KEY_FILE = str(key_file)
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    return settings


@pytest.fixture
def gate(settings):
    return apply_admin_gate(settings)


def _allow(*users: Any) -> None:
    row = access.current_settings()
    row.audience = Audience.LISTED
    row.save()
    row.people.set(users)


def _answered(user: Any, **extra: Any) -> Question:
    fields: dict[str, Any] = {
        "user": user,
        "conversation": uuid.uuid4(),
        "text": "Mitu teemat oli igal aastal?",
        "status": QuestionStatus.ANSWERED,
        "model": "claude-opus-5-5",
        "rounds": 2,
        "steps": [
            {
                "tool": "query_data",
                "arguments": {"entity": "matters", "group_by": ["year"]},
                "outcome": "ok",
                "duration_ms": 41,
            }
        ],
        "card": {
            "answer": "2025. aastal oli teemasid kõige rohkem.",
            "definition": "Teema loetakse aasta järgi, mil see avati.",
            "suggestion": "",
            "tables": [TABLE],
            "dropped": [],
        },
    }
    fields.update(extra)
    return Question.objects.create(**fields)


# -- the card ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_card_shows_the_tools_table_its_picture_and_how_it_was_worked_out(client, on):
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    question = _answered(user, unverified=["45"])
    html = client.get(
        reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    ).content.decode()
    assert "2025. aastal oli teemasid kõige rohkem." in html
    assert "Teemad aastate kaupa" in html and "<td>30</td>" in html
    assert "<svg" in html
    assert "Kuidas see arvutati" in html and "<code>query_data</code>" in html
    assert "Teema loetakse aasta järgi" in html
    assert "kontrolli tabelist: 45" in html
    assert reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 1}) in html


def test_the_picture_is_drawn_only_from_numbers():
    assert chart.svg(TABLE).startswith("<svg")
    assert 'width="100%"' in chart.svg(TABLE)
    assert chart.svg({**TABLE, "chart": "none"}) == ""
    assert chart.svg({**TABLE, "rows": [[2024, "palju"], [2025, 3]]}) == ""
    assert chart.svg({**TABLE, "chart_y": ["missing"]}) == ""
    many = [[year, 1] for year in range(1900, 1900 + chart.MAX_CATEGORIES + 1)]
    assert chart.svg({**TABLE, "rows": many}) == ""


def test_model_and_record_text_in_the_picture_is_escaped():
    """The picture is inlined with mark_safe: every text the model or a record wrote
    (title, headers, categories) must reach it as text, never as markup."""
    from xml.etree import ElementTree

    hostile = '<script>alert(1)</script>"&<>'
    drawn = chart.svg(
        {
            **TABLE,
            "title": hostile,
            "headers": [hostile, hostile],
            "rows": [[hostile, 1], ["x</text><script>", 2]],
            "chart_x": "year",
        }
    )
    assert drawn.startswith("<svg")
    assert "<script" not in drawn and "</text><script>" not in drawn
    ElementTree.fromstring(drawn)  # noqa: S314 - our own output; well-formed means nothing escaped a node


@pytest.mark.django_db
def test_a_card_table_downloads_as_csv_for_its_asker_only_and_is_audited(client, on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    question = _answered(user)
    url = reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 1})

    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(user)
    assert (
        client.get(
            reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 2})
        ).status_code
        == 404
    )

    reply = client.get(url)
    assert reply.status_code == 200
    body = reply.content.decode("utf-8-sig")
    assert body.splitlines()[:2] == ["Aasta;Teemasid", "2024;12"]
    event = SecurityAuditEvent.objects.get(event_type=SecurityEventType.EXPORT_GENERATED)
    assert event.detail["export"] == "stats_chat.table"
    assert "Mitu teemat" not in str(event.detail)


@pytest.mark.django_db
def test_feedback_is_stored_on_ones_own_question_only(client, on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    question = _answered(user)
    url = reverse("stats_chat:feedback", kwargs={"pk": question.pk})

    client.force_login(other)
    client.post(url, {"hinnang": Feedback.WRONG})
    question.refresh_from_db()
    assert question.feedback == ""

    client.force_login(user)
    reply = client.post(url, {"hinnang": Feedback.WRONG, "markus": "  arv   on vale "})
    assert reply.status_code == 302
    question.refresh_from_db()
    assert (question.feedback, question.feedback_note) == (Feedback.WRONG, "arv on vale")


# -- the tab -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_kusi_tab_shows_on_statistika_only_for_who_may_ask(client, settings):
    user, outsider = factories.UserFactory(), factories.UserFactory()
    ask_url = reverse("stats_chat:ask")
    client.force_login(user)
    assert f'href="{ask_url}"' not in client.get(reverse("reporting:dashboard")).content.decode()

    settings.STATS_CHAT_ENABLED = True
    _allow(user)
    assert f'href="{ask_url}"' in client.get(reverse("reporting:dashboard")).content.decode()
    client.force_login(outsider)
    assert f'href="{ask_url}"' not in client.get(reverse("reporting:dashboard")).content.decode()


# -- Haldus ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_haldus_page_is_for_a_verified_technical_administrator_while_on(client, settings, gate):
    url = reverse("stats_chat:admin")
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    assert client.get(url).status_code in (302, 404)
    assert "Küsi andmetelt" not in client.get(reverse("haldus:index")).content.decode()

    settings.STATS_CHAT_ENABLED = True
    page = client.get(url)
    assert page.status_code == 200
    html = page.content.decode()
    assert "Kes küsib" in html and "<strong>puudub</strong>" in html
    assert "Küsi andmetelt" in client.get(reverse("haldus:index")).content.decode()

    client.logout()
    admin, admin_secret = full_admin()
    verified(client, admin, admin_secret)
    assert client.get(url).status_code in (302, 403, 404)


@pytest.mark.django_db
def test_the_administrator_sets_who_asks_and_the_limits_and_it_is_logged(client, settings, gate):
    settings.STATS_CHAT_ENABLED = True
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    person = factories.UserFactory()
    reply = client.post(
        reverse("stats_chat:admin_save"),
        {"kes": Audience.LISTED, "inimesed": [str(person.pk)], "paevas": "10", "kulupiir": "12,50"},
    )
    assert reply.status_code == 302
    row = ChatSettings.objects.get()
    assert (row.audience, row.daily_limit, row.monthly_cap_eur) == (
        Audience.LISTED,
        10,
        Decimal("12.50"),
    )
    assert list(row.people.all()) == [person]
    change = ChatSettingsChange.objects.get()
    assert change.actor == tech and change.before["audience"] == Audience.NOBODY


@pytest.mark.django_db
def test_a_refused_setting_changes_nothing(client, settings, gate):
    settings.STATS_CHAT_ENABLED = True
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    for bad in ({"kulupiir": "0"}, {"kulupiir": "abc"}, {"paevas": "999"}, {"kes": "KÕIK"}):
        form = {"kes": Audience.EVERYONE, "paevas": "10", "kulupiir": "30"} | bad
        client.post(reverse("stats_chat:admin_save"), form)
    row = ChatSettings.objects.get()
    assert row.audience == Audience.NOBODY
    assert not ChatSettingsChange.objects.exists()

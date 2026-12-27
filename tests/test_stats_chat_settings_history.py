"""The settings' change history is written once in the database; questions still expire."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from app.stats_chat import services
from app.stats_chat.models import RETENTION_DAYS, ChatSettingsChange, Question
from tests import factories

pytestmark = pytest.mark.django_db

REFUSED = "does not permit"


def _change() -> ChatSettingsChange:
    return ChatSettingsChange.objects.create(after={"daily_limit": 10})


def test_a_written_row_can_be_neither_changed_nor_removed() -> None:
    rows = ChatSettingsChange.objects.filter(pk=_change().pk)
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        rows.update(after={})
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        rows.delete()
    assert rows.get().after == {"daily_limit": 10}


def test_old_questions_are_still_deleted() -> None:
    old = Question.objects.create(
        user=factories.UserFactory(), conversation=uuid.uuid4(), text="Mitu teemat?"
    )
    _change()
    services.forget_old(now=timezone.now() + dt.timedelta(days=RETENTION_DAYS + 1))
    assert not Question.objects.filter(pk=old.pk).exists()
    assert ChatSettingsChange.objects.count() == 1


def test_the_rule_can_be_taken_back_and_added_again() -> None:
    rows = ChatSettingsChange.objects.filter(pk=_change().pk)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    (leaf,) = executor.loader.graph.leaf_nodes("stats_chat")
    executor.migrate([("stats_chat", "0002_the_settings_row")])
    assert rows.update(after={}) == 1
    MigrationExecutor(connection).migrate([leaf])
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        rows.update(after={})

"""Confirming a proposal reads the Teema's values under the Teema's own lock."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from app.core.errors import DomainError
from app.matters.models import Matter
from app.reporting import classification
from app.reporting.models import ClassificationSuggestion
from app.taxonomy.models import PolicyArea
from tests import factories

pytestmark = pytest.mark.django_db


def test_the_teema_is_locked_before_its_values_are_read(specialist):
    matter = factories.MatterFactory()
    first, second = PolicyArea.objects.filter(
        key__in=[area.key for area in classification.offered_areas()]
    ).order_by("key")[:2]
    matter.policy_areas.add(first)
    proposal = ClassificationSuggestion.objects.create(
        matter=matter, policy_area_keys=[second.key], confidence="h", source="test"
    )
    with CaptureQueriesContext(
        connection,
    ) as captured:
        classification.accept(proposal, actor=specialist)
    statements = [query["sql"] for query in captured.captured_queries]
    locked = next(
        i for i, sql in enumerate(statements) if "matters_matter" in sql and "NO KEY UPDATE" in sql
    )
    read = next(
        i
        for i, sql in enumerate(statements)
        if "matters_matter_policy_areas" in sql and sql.startswith("SELECT")
    )
    assert locked < read
    assert set(matter.policy_areas.all()) == {first, second}


def test_a_teema_deleted_meanwhile_is_refused_in_words(specialist):
    matter = factories.MatterFactory()
    proposal = ClassificationSuggestion.objects.create(
        matter=matter,
        policy_area_keys=[classification.offered_areas()[0].key],
        confidence="h",
        source="test",
    )
    Matter.objects.filter(pk=matter.pk).update(deleted_at=timezone.now())
    with pytest.raises(DomainError, match="juba otsustatud"):
        classification.accept(proposal, actor=specialist)
    assert classification.accept_many([proposal], actor=specialist) == 0

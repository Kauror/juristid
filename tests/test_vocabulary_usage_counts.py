"""Märksõnad and the vocabularies count live Teemad, and a name is found without its accents."""

from __future__ import annotations

import pytest
from django.utils import timezone

from app.matters.models import Matter, TagAssignment
from app.reference_data import inventory
from app.taxonomy.administration import search_tags, tag_usage
from app.taxonomy.models import PolicyArea, Tag
from tests import factories

pytestmark = pytest.mark.django_db


def _tag(name: str, key: str) -> Tag:
    return Tag.objects.create(name_et=name, key=key)


def test_a_deleted_teema_is_not_counted():
    tag = _tag("Näidismärksõna", "naidis-x")
    area = PolicyArea.objects.order_by("key").first()
    live, deleted = factories.MatterFactory(), factories.MatterFactory()
    for matter in (live, deleted):
        TagAssignment.objects.create(matter=matter, tag=tag)
        matter.policy_areas.add(area)
        factories.SubmissionFactory(matter=matter).tag_assignments.create(tag=tag)
    assert (tag_usage(tag).matters, tag_usage(tag).submissions) == (2, 2)

    Matter.objects.filter(pk=deleted.pk).update(deleted_at=timezone.now())
    assert (tag_usage(tag).matters, tag_usage(tag).submissions) == (1, 1)
    assert inventory._policy_areas().get(pk=area.pk).usage == 1


def test_a_name_is_found_without_its_estonian_letters():
    # The key is not a spelling of the name, so only the name can match.
    tag = _tag("Tööstusõnnetus", "kood-17")
    assert tag in search_tags("toostusonnetus")
    assert tag in search_tags("Tööstusõnnetus")
    assert tag not in search_tags("kaubandus")

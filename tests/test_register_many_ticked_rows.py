"""Many ticked Teemad: the form is accepted, and the answer says what was left out."""

from __future__ import annotations

import uuid

import pytest
from django.conf import settings
from django.urls import reverse

from app.matters import handover_views
from app.matters.models import Matter
from app.matters.register_views import PAGE_SIZE_ALL_BOUND
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("route", ["matters:bulk_handover", "matters:bulk_review"])
def test_ticks_over_the_limit_are_counted_as_left_out(
    client, specialist, monkeypatch, route
) -> None:
    monkeypatch.setattr(handover_views, "HANDOVER_LIMIT", 2)
    taker = factories.UserFactory()
    ticked = [factories.MatterFactory(owner=factories.UserFactory()) for _ in range(5)]
    client.force_login(specialist)

    body = client.post(
        reverse(route),
        {"owner": str(taker.pk), "teemad": [str(matter.pk) for matter in ticked]},
        follow=True,
    ).content.decode()

    assert "3 jäi " in body
    if route == "matters:bulk_handover":
        assert Matter.objects.filter(owner=taker).count() == 2


def test_every_row_the_page_can_show_may_be_ticked(client, specialist) -> None:
    assert settings.DATA_UPLOAD_MAX_NUMBER_FIELDS >= PAGE_SIZE_ALL_BOUND + 10
    matter = factories.MatterFactory(title="Pakendiseadus")
    client.force_login(specialist)
    ids = [str(matter.pk), *(str(uuid.uuid4()) for _ in range(PAGE_SIZE_ALL_BOUND - 1))]

    response = client.post(reverse("matters:export_table"), {"paring": "", "teemad": ids})

    assert response.status_code == 200

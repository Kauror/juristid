"""The opinion list's «← Statistika» keeps the person the list was narrowed to."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

YEAR = {"periood": "aasta", "aasta": "2026"}


@pytest.mark.parametrize("by", ["vastutaja", "jurist"])
def test_the_way_back_keeps_the_period_and_the_person(client, department_head, by):
    owner = factories.UserFactory(display_name="Näidis Nele")
    factories.MatterFactory(owner=owner, reference_year=2026, reference_number=1)
    client.force_login(department_head)
    key = f"u:{owner.pk}"

    shown = client.get(
        reverse("reporting:opinion_rows"),
        {**YEAR, by: str(owner.pk) if by == "vastutaja" else key},
    )
    back = shown.context["back_url"]

    assert parse_qs(urlsplit(back).query) == {**{k: [v] for k, v in YEAR.items()}, "jurist": [key]}
    page = client.get(back)
    assert page.context["jurist"] == key


def test_an_unnarrowed_list_goes_back_to_everybody(client, department_head):
    client.force_login(department_head)
    back = client.get(reverse("reporting:opinion_rows"), YEAR).context["back_url"]
    assert "jurist" not in parse_qs(urlsplit(back).query)

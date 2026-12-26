"""Two edges of the register address: a range the wrong way round, and «every state»."""

from __future__ import annotations

import pytest
from django.http import QueryDict
from django.urls import reverse

from app.matters.models import SavedRegisterView
from app.matters.register_filters import RANGE_ERROR
from app.matters.saved_views import personal_views
from tests import factories

pytestmark = pytest.mark.django_db


def test_a_commencement_range_typed_backwards_says_so(client, specialist) -> None:
    factories.MatterFactory(title="Pakendiseadus")
    client.force_login(specialist)

    response = client.get(
        reverse("matters:matter_list"),
        {"joustub_alates": "1.5.2027", "joustub_kuni": "1.4.2027"},
    )

    assert response.context["total"] == 0
    assert RANGE_ERROR in response.content.decode()
    # The dates typed stay in their boxes.
    assert response.context["filters"]["joustub_alates"] == "1.5.2027"
    assert response.context["filters"]["joustub_kuni"] == "1.4.2027"


@pytest.mark.parametrize(
    ("address", "marked"),
    [
        ("vastutaja=puudub", {"Avatud"}),
        ("olek=avatud&vastutaja=puudub", {"Avatud"}),
        ("olek=&vastutaja=puudub", {"Iga olek"}),
        ("olek=koik&vastutaja=puudub", {"Iga olek"}),
    ],
)
def test_only_the_view_with_the_same_status_is_marked(specialist, address, marked) -> None:
    SavedRegisterView.objects.create(user=specialist, name="Avatud", query="vastutaja=puudub")
    SavedRegisterView.objects.create(
        user=specialist, name="Iga olek", query="olek=&vastutaja=puudub"
    )

    views = personal_views(specialist, QueryDict(address))

    assert {view.name for view in views if view.active} == marked

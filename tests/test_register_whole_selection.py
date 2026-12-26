"""«Vali kõik N» acts on the N Teemad the page counted, and on nothing else."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from app.matters.models import Matter
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")
MATCHES = 27


@pytest.fixture
def searched_register(client, specialist):
    """27 open matches on two pages, three open Teemad without the word, one closed match."""
    owner = factories.UserFactory()
    matching = [
        factories.MatterFactory(owner=owner, title=f"Pakendiseadus {number}")
        for number in range(MATCHES)
    ]
    others = [
        factories.MatterFactory(owner=owner, title=f"Töölepingu eelnõu {number}")
        for number in range(3)
    ]
    closed = factories.MatterFactory(
        owner=owner,
        title="Pakendiseadus suletud",
        is_open=False,
        closed_at=timezone.now(),
        disposition=Disposition.COMPLETED,
    )
    client.force_login(specialist)
    return owner, matching, others, closed


def _page_and_address(client, params: dict[str, str]) -> tuple[int, str]:
    """The number «Vali kõik» prints and the address its form sends back."""
    response = client.get(REGISTER, params)
    body = response.content.decode()
    printed = re.search(r"Vali kõik (\d+)", body)
    assert printed is not None
    paring = response.context["query_string"]
    assert f'name="paring" value="{escape(paring)}"' in body
    return int(printed.group(1)), paring


@pytest.mark.parametrize("order", [{}, {"jarjestus": "title", "kaupa": "25"}])
def test_everything_chosen_on_page_two_of_a_search_hands_over_the_counted(
    client, searched_register, order
) -> None:
    owner, matching, others, closed = searched_register
    taker = factories.UserFactory()
    counted, paring = _page_and_address(client, {"q": "pakendiseadus", "leht": "2", **order})
    assert counted == MATCHES

    client.post(
        reverse("matters:bulk_handover"),
        {"owner": str(taker.pk), "koik": "1", "paring": paring},
    )

    moved = set(Matter.objects.filter(owner=taker).values_list("pk", flat=True))
    assert moved == {matter.pk for matter in matching}
    assert set(Matter.objects.filter(owner=owner).values_list("pk", flat=True)) == {
        closed.pk,
        *(matter.pk for matter in others),
    }


def test_everything_chosen_after_a_search_asks_only_about_the_counted(
    client, searched_register, monkeypatch
) -> None:
    from app.notifications import review_requests

    _owner, matching, _others, _closed = searched_register
    asked: list[Matter] = []
    real = review_requests.request_review

    def request_review(matters, *, actor):
        asked.extend(matters)
        return real(matters, actor=actor)

    monkeypatch.setattr(review_requests, "request_review", request_review)
    counted, paring = _page_and_address(client, {"q": "pakendiseadus", "leht": "2"})

    client.post(reverse("matters:bulk_review"), {"koik": "1", "paring": paring})

    assert len(asked) == counted == MATCHES
    assert {matter.pk for matter in asked} == {matter.pk for matter in matching}


def test_a_search_word_the_register_refuses_chooses_nothing(client, searched_register) -> None:
    from app.search.services import MAX_QUERY_CHARACTERS

    taker = factories.UserFactory()
    client.post(
        reverse("matters:bulk_handover"),
        {
            "owner": str(taker.pk),
            "koik": "1",
            "paring": "q=" + "x" * (MAX_QUERY_CHARACTERS + 1),
        },
    )
    assert not Matter.objects.filter(owner=taker).exists()

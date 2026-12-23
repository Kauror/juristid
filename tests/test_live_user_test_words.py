"""Live user test 10.12.2026, PR 5: words, sorting and navigation.

L-228 the title sort is Estonian alphabetical, case set aside.
L-177 ``?leht=0`` opens the first page.
L-280 a one-letter search is not run, and the page says so.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.models import Matter
from app.matters.register_selection import ordered
from app.matters.register_views import _page_number
from tests import factories

pytestmark = pytest.mark.django_db


def test_titles_sort_in_estonian_order(specialist):
    for title in (
        "Ärikinnisvara",
        "andmeedastus",
        "Vee seadus",
        "Zooloogia",
        "Ühistransport",
        "Arvamus",
    ):
        factories.MatterFactory(title=title, owner=specialist)

    titles = list(
        ordered(Matter.objects.all(), "title", specialist).values_list("title", flat=True)
    )

    assert titles == [
        "andmeedastus",
        "Arvamus",
        "Zooloogia",
        "Vee seadus",
        "Ärikinnisvara",
        "Ühistransport",
    ]  # z after s


def test_a_page_below_one_is_the_first():
    assert _page_number("0") == 1
    assert _page_number("-3") == 1
    assert _page_number("4") == 4
    assert _page_number("abc") == "abc"


def test_a_one_letter_search_is_not_run(client, specialist):
    client.force_login(specialist)

    body = client.get(reverse("search:search"), {"q": "a"}).content.decode()

    assert "data-query-too-short" in body

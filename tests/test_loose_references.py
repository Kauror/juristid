"""Spans of years and amounts are searched as text; a typed reference still opens its Teema."""

from __future__ import annotations

import pytest

from app.matters.models import Matter
from app.search.indexing import indexable_matters, refresh_matters
from app.search.services import search_documents
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def titled(db):
    def make(*titles: str) -> None:
        for title in titles:
            matter = factories.MatterFactory(title=title)
            refresh_matters(indexable_matters().filter(pk=matter.pk))

    return make


@pytest.fixture
def found(specialist):
    def run(query: str) -> list[str]:
        rows = search_documents(query=query, user=specialist)
        return list(dict.fromkeys(rows.values_list("matter__title", flat=True)))

    return run


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("2021-2027", "Struktuurifondid 2021-2027"),
        ("2021 2027", "Struktuurifondid 2021-2027"),
        ("40 000", "Piirmäär 40 000 eurot"),
        ("2000 000", "Toetus 2000 000 eurot"),
    ],
)
def test_a_span_of_years_or_an_amount_is_text(titled, found, query, title) -> None:
    titled(title)
    assert Matter.reference_q(query) is None
    assert found(query) == [title]


@pytest.mark.parametrize("query", ["2026_184", "2026-184", "2026 184", "2026_2027"])
def test_a_reference_is_still_a_reference(query) -> None:
    assert Matter.reference_q(query) is not None

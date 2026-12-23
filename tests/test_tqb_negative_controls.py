"""TQ-B negative controls for search paths added after the r99 authorisation sweep.

The bill-mark path (QA-01 F-01 / QA-02 A1, r108) answers a query that is only a
Riigikogu mark from its own query shape — the `simple` vector, an exact-title
arm and a subquery over ``Matter.all_objects`` — rather than through the
ordinary tiers r99's sweep exercised. These hold it to the same boundary as
tests/test_search_authorization.py: an outsider (docs/adr/0181: ADMINISTRATOR
without a grant) learns nothing about a RESTRICTED Teema, not a row and not a
count; the owner and a business reader still find it.
"""

from __future__ import annotations

import pytest

from app.core.enums import Visibility
from app.matters.matter_create_services import create_matter
from app.search.indexing import indexable_matters, refresh_matters
from app.search.services import matching_matter_ids, result_count, search_matters

pytestmark = pytest.mark.django_db

MARKED = "Sünteetiline salajane eelnõu 4711 SE"
EXACT = "4712 SE"


@pytest.fixture
def secrets_world(db, specialist):
    marked = create_matter(
        title=MARKED, owner=specialist, reference_year=2026, visibility=Visibility.RESTRICTED
    )
    exact = create_matter(
        title=EXACT, owner=specialist, reference_year=2026, visibility=Visibility.RESTRICTED
    )
    refresh_matters(indexable_matters().filter(pk__in=[marked.pk, exact.pk]))
    return {"marked": marked, "exact": exact}


def _ids(query: str, user) -> set:
    return {row["matter_id"] for row in matching_matter_ids(query=query, user=user)}


@pytest.mark.parametrize("query", ["4711SE", "4711 SE", "4711-se", "4712 SE", "4712SE"])
def test_an_outsider_finds_no_restricted_teema_by_its_bill_mark(
    secrets_world, administrator, query
) -> None:
    assert search_matters(query=query, user=administrator) == []
    assert result_count(query=query, user=administrator) == 0
    assert _ids(query, administrator) == set()


@pytest.mark.parametrize(("query", "key"), [("4711SE", "marked"), ("4712 SE", "exact")])
def test_the_owner_and_a_reader_still_find_it(
    secrets_world, specialist, reader, query, key
) -> None:
    wanted = secrets_world[key].pk
    assert wanted in _ids(query, specialist)
    assert wanted in _ids(query, reader)

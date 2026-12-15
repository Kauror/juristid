"""The search page's rows and total, read the cheapest way (JPERF-006, revised 2026-12-15).

The 2026-10-17 audit found word search scanning the whole projection twice for a
common word, and folded the total into the ranking statement. Since
`index_first` (2026-12-09) both statements are index scans, and the folded total
made PostgreSQL rank every match before cutting the page: on production
«eelnõu» took 2.43 s as one statement against 1.21 s + 0.85 s as two
(_worklogs/speed-2026-12-15). So the page now reads its rows, then counts keys
only, and only when the page is full; a page that is not full is the last one
and its rows already give the total.

Held here:

* **The same page, for every persona and every page number.** The oracle is
  `Paginator(_ranked(...)).get_page(...)`, run in the same test on the search
  suite's own corpus, which has restricted Matters, restricted children and
  every persona the authorization rules distinguish. Rows, order, tiers,
  relevance, the total, the page number and the page links must agree,
  including for malformed and out-of-range page numbers.
* **No total inside the ranking statement, at most one count after it,** and
  the audit's budget of 10 queries for the whole search view.
"""

from __future__ import annotations

import pytest
from django.core.paginator import Paginator
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.search import services
from tests import search_corpus
from tests.search_statements import reads

pytestmark = pytest.mark.django_db

#: PERFORMANCE-AUDIT.md §10: word search ≤ 10 queries.
SEARCH_QUERY_BUDGET = 10


QUERIES = ("seadus", "seaduse eelnõu", "tähtaja", "xylofonimängija")
PAGE_NUMBERS = (None, 1, 2, 3, "2", 99, 0, -1, "abc", 1.5, 2.0, "", "99999999999999999999999")


@pytest.fixture
def corpus(db):
    return search_corpus.build()


def _old_page(query, user, page_number, per_page):
    """`search_page`'s paging as it stood: a `COUNT(*)`, then the slice."""
    term = services.clean_query(query)
    return Paginator(services._ranked(term, user), per_page).get_page(page_number)


def _shape(page):
    return (
        [(pk, tier, round(relevance or 0.0, 6)) for pk, tier, relevance in page.object_list],
        page.number,
        page.paginator.count,
        page.paginator.num_pages,
        page.has_next(),
        page.has_previous(),
    )


def test_every_page_is_the_page_the_old_paging_drew(corpus):

    # Since docs/adr/0181 the administrator and the persona-less gate viewer read
    # nothing, so their pages are compared but are always empty; the
    # non-vacuity bound is taken over the personas that read.
    outsiders = {"administrator", "department_viewer"}
    compared = non_empty = 0
    for persona, user in search_corpus.personas(corpus).items():
        for query in QUERIES:
            for per_page in (7, services.RESULTS_PER_PAGE):
                for number in PAGE_NUMBERS:
                    term = services.clean_query(query)
                    new = services._counted_page(term, user, number, per_page)
                    old = _old_page(query, user, number, per_page)
                    assert _shape(new) == _shape(old), (persona, query, per_page, number)
                    if persona in outsiders:
                        assert not old.object_list, (persona, query)
                        continue
                    compared += 1
                    non_empty += bool(old.object_list)
    assert non_empty > compared // 2


def test_the_rendered_results_are_the_same_for_a_reader_and_a_specialist(corpus):
    """Through `search_page` itself: the presented rows, in order, and the total."""
    for user in (corpus.specialist, corpus.reader):
        for number in (1, 2, 99):
            new = services.search_page(query="seadus", user=user, page_number=number, per_page=7)
            old = _old_page("seadus", user, number, 7)
            assert [r.matter.pk for r in new.results] == [
                services._present(list(old.object_list), term="seadus", user=user)[i].matter.pk
                for i in range(len(old.object_list))
            ]
            assert new.total == old.paginator.count


def _searches(captured):
    return [q["sql"] for q in captured.captured_queries if "search_searchdocument" in q["sql"]]


def test_a_full_page_counts_its_total_apart_after_the_rows(corpus):
    with CaptureQueriesContext(connection) as captured:
        page = services.search_page(
            query="seadus", user=corpus.specialist, page_number=1, per_page=2
        )
    assert page.total > 2
    sql = _searches(captured)
    counts = [q for q in sql if q.startswith("SELECT COUNT(*) FROM (")]
    assert len(counts) == 1, sql
    assert not any("OVER ()" in q for q in sql)
    assert not any(q.startswith("EXPLAIN") for q in sql)
    ranking = next(i for i, q in enumerate(sql) if "match_tier" in q or "relevance" in q)
    assert ranking < sql.index(counts[0])


def test_a_page_that_is_not_full_is_not_counted(corpus):
    with CaptureQueriesContext(connection) as captured:
        page = services.search_page(
            query="seadus", user=corpus.specialist, page_number=1, per_page=1000
        )
    assert 0 < page.total < 1000
    assert page.total == len(page.results)
    assert not any("COUNT(" in q for q in _searches(captured))


def test_the_search_view_stays_within_its_query_budget(client, corpus):
    client.force_login(corpus.specialist)
    with CaptureQueriesContext(connection) as captured:
        response = client.get(reverse("search:search"), {"q": "seadus"})
    assert response.status_code == 200
    assert len(reads(captured)) <= SEARCH_QUERY_BUDGET

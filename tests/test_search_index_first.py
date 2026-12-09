"""Search plans with the projection's indexes preferred, and changes nothing else (2026-12-09).

On production the planner read every row's vectors for an ordinary word — a
sequential scan it costed by the table's 60 MB and not by the 900 MB of vectors
behind it — and the search page took 2.5 to 3 seconds where the indexes answer
in 0.1 to 0.4. `services.index_first` turns sequential scans off for the
search statements only. What is held here: the setting never leaks past the
block, and every page is the page it was.
"""

from __future__ import annotations

import pytest
from django.db import connection, transaction

from app.search import services
from tests import search_corpus

pytestmark = pytest.mark.django_db

QUERIES = ("seadus", "seaduse eelnõu", "tähtaja", "xylofonimängija", "-seadus eelnõu")


def _seqscan() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW enable_seqscan")
        return cursor.fetchone()[0]


def test_the_setting_is_off_inside_and_as_it_was_after():
    assert _seqscan() == "on"
    with services.index_first():
        assert _seqscan() == "off"
    assert _seqscan() == "on"


def test_an_error_inside_puts_the_setting_back():
    with transaction.atomic():
        with pytest.raises(RuntimeError):
            with services.index_first():
                raise RuntimeError
        assert _seqscan() == "on"


def test_a_setting_already_off_stays_off():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
        with services.index_first():
            pass
        assert _seqscan() == "off"


@pytest.fixture
def corpus(db):
    return search_corpus.build()


def _shape(found):
    return (
        [
            (r.matter.pk if r.matter else None, r.match_kind, round(r.rank, 6))
            for r in found.results
        ],
        found.total,
        found.page.number,
    )


def test_every_page_is_the_page_without_it(corpus, monkeypatch):
    """`search_page` with `index_first`, against the same call with it a no-op."""
    new = {}
    for persona, user in search_corpus.personas(corpus).items():
        for query in QUERIES:
            for number in (1, 2):
                new[persona, query, number] = _shape(
                    services.search_page(query=query, user=user, page_number=number, per_page=7)
                )
    monkeypatch.setattr(services, "index_first", _no_op)
    non_empty = 0
    for persona, user in search_corpus.personas(corpus).items():
        for query in QUERIES:
            for number in (1, 2):
                old = _shape(
                    services.search_page(query=query, user=user, page_number=number, per_page=7)
                )
                assert new[persona, query, number] == old, (persona, query, number)
                non_empty += bool(old[0])
    assert non_empty


class _no_op:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False

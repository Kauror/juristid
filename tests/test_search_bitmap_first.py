"""The facets and the grouped Teemad read the matches as one bitmap (QA w2-06, 2026-12-17).

Since the search rework (KO 17.12.2026) the page counts its facets and groups
its Teemad over every match, with no ``LIMIT`` to decide an order. Under
`index_first` alone the planner walked the whole projection through the
``matter_id`` btree for both, the whole predicate a filter on each of 97,000
rows: 1.2 and 0.6 seconds for «eelnõu» on production. `services.bitmap_first`
turns plain index scans off as well for exactly those statements, and the
same statements read through the GIN and trigram indexes as a bitmap: 0.35
and 0.5 seconds. What is held here: the setting never leaks past the block,
those two statements and nothing else run under it, and every facet and every
grouped page is the one it was.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import pytest
from django.db import connection, transaction

from app.search import services
from app.search.filters import SearchFilters
from tests import search_corpus

pytestmark = pytest.mark.django_db

QUERIES = ("seadus", "seaduse eelnõu", "tähtaja", "xylofonimängija", "-seadus eelnõu")


def _indexscan() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW enable_indexscan")
        return cursor.fetchone()[0]


def test_the_setting_is_off_inside_and_as_it_was_after():
    with transaction.atomic():
        assert _indexscan() == "on"
        with services.index_first(), services.bitmap_first():
            assert _indexscan() == "off"
        assert _indexscan() == "on"


def test_an_error_inside_puts_the_setting_back():
    with transaction.atomic():
        with pytest.raises(RuntimeError):
            with services.index_first(), services.bitmap_first():
                raise RuntimeError
        assert _indexscan() == "on"


@pytest.fixture
def corpus(db):
    return search_corpus.build()


def _facets(user, query):
    filters = SearchFilters.from_query({})
    return services.search_facets(
        query=query,
        user=user,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user, facets=True),
    )


def _grouped(user, query, order, number, total=None):
    filters = SearchFilters.from_query({})
    found = services.search_grouped_page(
        query=query,
        user=user,
        page_number=number,
        per_page=3,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user),
        order=order,
        total=total,
    )
    return (
        [
            (
                group.matter.pk,
                group.title_hit.matter.pk if group.title_hit else None,
                [(r.source_kind, r.match_kind, round(r.rank, 6)) for r in group.hits],
                group.hit_count,
            )
            for group in found.groups
        ],
        found.page.number,
        found.page.paginator.count,
    )


def _everything(corpus):
    seen: dict[tuple[Any, ...], Any] = {}
    for persona, user in search_corpus.personas(corpus).items():
        for query in QUERIES:
            facets = _facets(user, query)
            seen[persona, query, "facets"] = sorted(facets, key=repr)
            teemad = sum(facet.teemad for facet in facets)
            for order in services.GROUP_ORDERINGS:
                # A full first page counts its Teemad; past it the view passes
                # the facets' Teemad as the total, and past the last page that
                # total picks the last page.
                seen[persona, query, order, 1] = _grouped(user, query, order, 1)
                for number in (2, 99):
                    seen[persona, query, order, number] = _grouped(
                        user, query, order, number, teemad
                    )
    return seen


def test_every_facet_and_grouped_page_is_the_one_without_it(corpus, monkeypatch):
    """The two statements with `bitmap_first`, against the same calls with it a no-op."""
    new = _everything(corpus)
    monkeypatch.setattr(services, "bitmap_first", _no_op)
    old = _everything(corpus)
    assert new == old
    assert any(value for key, value in old.items() if key[2] == "facets")
    assert any(value[0] for key, value in old.items() if key[2] != "facets")


@contextmanager
def _aggregates_planned(found: list[dict]):
    """Each aggregate over the projection, with its plan and the setting it ran under."""

    def wrapper(execute, sql, params, many, context):
        if '"search_searchdocument"' in sql and "GROUP BY" in sql and not many:
            # The driver's own cursor: the wrapper's would come back here.
            cursor = context["cursor"].cursor
            cursor.execute("SHOW enable_indexscan")
            (setting,) = cursor.fetchone()
            cursor.execute("EXPLAIN (FORMAT JSON) " + sql, params)
            (plan,) = cursor.fetchone()
            if isinstance(plan, str):
                plan = json.loads(plan)
            found.append({"sql": sql, "indexscan": setting, "plan": plan[0]["Plan"]})
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield


def _nodes(node: dict):
    yield node
    for child in node.get("Plans", []) or []:
        yield from _nodes(child)


def test_the_facets_and_the_grouped_teemad_are_read_as_a_bitmap(corpus):
    """The plan choice the finding measured, held: no plain index walk of the projection."""
    user = corpus.department_head
    found: list[dict] = []
    with _aggregates_planned(found):
        _facets(user, "seadus")
        _grouped(user, "seadus", services.ORDER_OPEN_FIRST, 1)
        _grouped(user, "seadus", services.ORDER_OPEN_FIRST, 2)  # a full page: counted
    assert len(found) >= 3, [f["sql"][:80] for f in found]
    for statement in found:
        assert statement["indexscan"] == "off", statement["sql"][:200]
        scans = [
            node["Node Type"]
            for node in _nodes(statement["plan"])
            if node.get("Relation Name") == "search_searchdocument"
        ]
        assert scans, statement["sql"][:200]
        assert set(scans) == {"Bitmap Heap Scan"}, (scans, statement["sql"][:200])
    assert _indexscan() == "on"


def test_the_best_hits_of_the_page_teemad_are_not_under_it(corpus):
    """A few Teemad's rows, which the ``matter_id`` index serves: planned as before."""
    seen = []

    def wrapper(execute, sql, params, many, context):
        if '"search_searchdocument"' in sql and "ROW_NUMBER()" in sql:
            cursor = context["cursor"].cursor
            cursor.execute("SHOW enable_indexscan")
            seen.append(cursor.fetchone()[0])
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        groups, _number, _count = _grouped(
            corpus.department_head, "seadus", services.ORDER_OPEN_FIRST, 1
        )
    assert groups
    assert seen == ["on"]


class _no_op:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False

"""Search hits under their Teema (KO 17.12.2026): open Teemad first, each with
its best three hits, «Näita kõiki N vastet selles teemas», «Rühmita: Ei»."""

from __future__ import annotations

import pytest
from django.db.models import Q
from django.test import Client

from app.matters.closure_services import close_matter
from app.search.filters import SearchFilters
from app.search.services import GROUP_HITS, search_grouped_page
from tests import factories

WORD = "Pudelitagatis"


@pytest.fixture
def world(db):
    me = factories.UserFactory(display_name="Mari Maasikas")
    closed = factories.MatterFactory(title=f"A {WORD} suletud", owner=me)
    many = factories.MatterFactory(title="B ilma sõnata", owner=me)
    for n in range(GROUP_HITS + 2):
        factories.EntryFactory(matter=many, body=f"Märge {n}: {WORD} jutt")
    close_matter(matter=closed, disposition="COMPLETED", actor=me)
    return me, closed, many


def _grouped(user, **params):
    filters = SearchFilters.from_query(params)
    return search_grouped_page(
        query=WORD,
        user=user,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user),
        order=filters.order,
    )


def test_one_group_per_teema_open_first_with_its_best_hits(world):
    me, closed, many = world
    found = _grouped(me)
    assert [g.matter.pk for g in found.groups] == [many.pk, closed.pk]
    first = found.groups[0]
    assert first.title_hit is None
    assert len(first.hits) == GROUP_HITS
    assert first.hit_count == GROUP_HITS + 2
    assert first.more == 2
    assert found.groups[1].title_hit is not None
    assert found.page.paginator.count == 2


def test_the_page_groups_and_links_to_the_rest(world):
    me, _closed, many = world
    client = Client()
    client.force_login(me)
    html = client.get("/otsing/", {"q": WORD}).content.decode()
    assert "data-search-groups" in html
    assert html.count("data-search-group>") == 2
    assert f"Näita kõiki {GROUP_HITS + 2} vastet selles teemas" in html
    assert f"teema={many.pk}" in html
    assert "Suletud · 1" in html

    one = client.get("/otsing/", {"q": WORD, "teema": str(many.pk)}).content.decode()
    assert "data-search-groups" not in one
    assert "data-teema-filter" in one
    assert one.count('class="resultrow') == GROUP_HITS + 2

    flat = client.get("/otsing/", {"q": WORD, "ruhmita": "ei"}).content.decode()
    assert "data-search-groups" not in flat
    assert flat.count('class="resultrow') == GROUP_HITS + 3


def test_the_teemad_tab_is_never_grouped():
    assert not SearchFilters.from_query({"liik": "teemad"}).grouped
    assert SearchFilters.from_query({"liik": "dokumendid"}).grouped
    assert not SearchFilters.from_query({"ruhmita": "ei"}).grouped
    assert SearchFilters.from_query({"ruhmita": "ei"}).params() == {"ruhmita": "ei"}


def test_a_continued_teema_says_where_its_work_went_under_its_heading(world):
    from app.workflow.enums import Disposition

    me, _closed, _many = world
    old = factories.MatterFactory(title=f"{WORD} vana etapp", owner=me)
    new = factories.MatterFactory(title="Uus etapp", owner=me)
    close_matter(matter=old, disposition=Disposition.SUPERSEDED, actor=me, successor=new)
    client = Client()
    client.force_login(me)
    html = client.get("/otsing/", {"q": WORD}).content.decode()
    line = html.split('class="resultrow__continuation"', 1)[1].split("</div>", 1)[0]
    assert "Jätkub teemas" in line
    assert new.display_reference in line


def test_one_teema_an_outsider_cannot_see_yields_nothing_and_names_nothing(world, administrator):
    """The search's own boundary (docs/adr/0181): an outsider reads nothing,
    and the address's Teema id is never looked up to name it."""
    _me, closed, _many = world
    client = Client()
    client.force_login(administrator)
    html = client.get("/otsing/", {"q": WORD, "teema": str(closed.pk)}).content.decode()
    assert closed.title not in html
    assert "data-teema-filter" not in html
    assert 'class="resultrow' not in html


def test_a_page_past_the_end_of_a_query_that_matches_nothing_is_an_empty_first_page(world):
    """F-01 (code QA 18.12): with no `total`, a page past the end is re-counted, and a
    narrowing that compiles to nothing (`pk__in=[]`) raised EmptyResultSet there."""
    me, _closed, _many = world
    found = search_grouped_page(query=WORD, user=me, page_number=3, narrowing=Q(pk__in=[]))
    assert found.groups == []
    assert found.page.number == 1
    assert found.page.paginator.count == 0

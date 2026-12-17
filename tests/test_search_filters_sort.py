"""Search filters round 2 (KO 17.12.2026): Avatud/Suletud with counts, Vastutaja,
Muudetud, Järjesta, open Teemad first and marked, the Teemad tab as a table."""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import Client
from django.utils import timezone

from app.matters.models import Matter
from app.matters.services import close_matter
from app.search.filters import SearchFilters
from app.search.services import (
    ORDER_CHANGED,
    ORDER_OPEN_FIRST,
    ORDER_TITLE,
    search_facets,
    search_page,
)
from tests import factories

WORD = "Pudelitagatis"


@pytest.fixture
def world(db):
    me = factories.UserFactory(display_name="Mari Maasikas")
    other = factories.UserFactory(display_name="Jaan Tamm")
    closed = factories.MatterFactory(title=f"A {WORD} suletud", owner=me)
    close_matter(matter=closed, disposition="COMPLETED", actor=me)
    old = factories.MatterFactory(title=f"B {WORD} vana", owner=other)
    new = factories.MatterFactory(title=f"C {WORD} uus", owner=me)
    long_ago = timezone.now() - dt.timedelta(days=90)
    Matter.all_objects.filter(pk__in=[old.pk, closed.pk]).update(updated_at=long_ago)
    return me, other, closed, old, new


def _titles(user, **params):
    filters = SearchFilters.from_query(params)
    found = search_page(
        query=WORD,
        user=user,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user),
        order=filters.order,
    )
    return [r.matter.title for r in found.results if r.is_matter]


def test_open_teemad_come_first_by_default_and_each_order_holds(world):
    me, _other, closed, old, new = world
    assert _titles(me, liik="teemad")[-1] == closed.title
    assert _titles(me, liik="teemad", jarjesta=ORDER_TITLE) == [
        closed.title,
        old.title,
        new.title,
    ]
    assert _titles(me, liik="teemad", jarjesta=ORDER_CHANGED)[0] == new.title


def test_owner_and_changed_narrow(world):
    me, other, closed, old, new = world
    assert _titles(me, liik="teemad", vastutaja=str(other.pk)) == [old.title]
    assert _titles(me, liik="teemad", muudetud="30p") == [new.title]
    today = timezone.localdate()
    assert sorted(
        _titles(
            me,
            liik="teemad",
            muudetud="vahemik",
            alates=(today - dt.timedelta(days=100)).isoformat(),
            kuni=(today - dt.timedelta(days=60)).isoformat(),
        )
    ) == sorted([closed.title, old.title])


def test_facets_count_open_closed_and_owners(world):
    me, other, *_ = world
    filters = SearchFilters.from_query({"liik": "teemad"})
    facets = search_facets(
        query=WORD,
        user=me,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(me, facets=True),
    )
    assert sum(n for is_open, _, _, n in facets if is_open) == 2
    assert sum(n for is_open, _, _, n in facets if is_open is False) == 1
    assert {owner for _, owner, _, _ in facets} == {me.pk, other.pk}


def test_the_teemad_tab_is_a_table_with_the_closed_divider(world):
    me, _other, _closed, *_ = world
    client = Client()
    client.force_login(me)
    html = client.get("/otsing/", {"q": WORD, "liik": "teemad"}).content.decode()
    assert "data-teemad-table" in html
    assert "searchtable__row--open" in html
    assert "Suletud · 1" in html
    assert 'Avatud <span class="segmented__count">2</span>' in html
    assert "Jaan Tamm" in html or "Jaan" in html
    assert "jarjesta=pealkiri" in html
    assert "vaste:" not in html


def test_the_default_order_is_not_in_the_links():
    assert SearchFilters.from_query({}).order == ORDER_OPEN_FIRST
    assert "jarjesta" not in SearchFilters.from_query({}).params()
    assert SearchFilters.from_query({"jarjesta": "x'"}).order == ORDER_OPEN_FIRST
    assert SearchFilters.from_query({"vastutaja": "nope"}).owner is None

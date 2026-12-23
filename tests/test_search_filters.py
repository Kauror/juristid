"""Search filters and the Postipoiss import note (QoL 2026-12-14).

The search page narrows by record kind, Teema state, reporting year and «Ainult
minu teemad». Every filter is a further condition on the reader's authorized
results, so the count and the pages are of the narrowed set; a malformed
parameter is no filter at all, never an error and never wider.
"""

from __future__ import annotations

import pytest
from django.test import Client

from app.matters.closure_services import close_matter
from app.matters.models import MatterProceduralDevelopment
from app.search.filters import KIND_GROUPS, SearchFilters, kinds_of
from app.search.models import SearchSourceKind
from app.search.services import is_import_note, search_page
from tests import factories

WORD = "Kilekottidemaks"


def _signed_in(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


# -- the parameters ----------------------------------------------------------


def test_every_kind_is_under_exactly_one_chip() -> None:
    seen: list[str] = []
    for key, _, _ in KIND_GROUPS:
        seen += list(kinds_of(key) or ())
    assert sorted(seen) == sorted(SearchSourceKind.values)
    assert SearchSourceKind.PROCEDURAL_DEVELOPMENT.value in (kinds_of("muu") or ())
    assert SearchSourceKind.MATTER.value not in (kinds_of("muu") or ())


def test_malformed_parameters_are_no_filter() -> None:
    junk = SearchFilters.from_query({"liik": "kõik'", "olek": "x", "aasta": "20x6", "minu": "jah"})
    assert junk == SearchFilters()
    assert not junk.active
    assert junk.source_kinds() is None
    assert junk.narrowing(None) is None
    assert SearchFilters.from_query({"aasta": "99999"}).year is None


def test_parameters_round_trip() -> None:
    params = {"liik": "arvamused", "olek": "suletud", "aasta": "2025", "minu": "1"}
    filters = SearchFilters.from_query(params)
    assert filters.active
    assert filters.params() == params
    assert filters.with_kind("").params() == {"olek": "suletud", "aasta": "2025", "minu": "1"}


# -- the results -------------------------------------------------------------


@pytest.fixture
def teemad(db):
    me = factories.UserFactory()
    other = factories.UserFactory()
    mine = factories.MatterFactory(title=f"{WORD} avatud", owner=me, reporting_year=2026)
    theirs = factories.MatterFactory(title=f"{WORD} kolleegi", owner=other, reporting_year=2025)
    closed = factories.MatterFactory(title=f"{WORD} suletud", owner=me, reporting_year=2025)
    close_matter(matter=closed, disposition="COMPLETED", actor=me)
    MatterProceduralDevelopment.objects.create(
        matter=theirs, title=f"{WORD} märge", note="Märkus.", created_by=other
    )
    return me, mine, theirs, closed


def _titles(user, **params) -> list[str]:
    filters = SearchFilters.from_query(params)
    found = search_page(
        query=WORD,
        user=user,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user),
    )
    assert found.total == len(found.results)
    return sorted(
        (result.source_title or result.matter.title)
        if not result.is_matter
        else result.matter.title
        for result in found.results
    )


def test_each_filter_narrows_the_results_and_the_count(teemad) -> None:
    me, mine, theirs, closed = teemad
    everything = _titles(me)
    assert len(everything) == 4

    assert _titles(me, liik="teemad") == sorted([mine.title, theirs.title, closed.title])
    assert _titles(me, liik="muu") == [f"{WORD} märge"]
    assert _titles(me, olek="suletud") == [closed.title]
    assert _titles(me, olek="avatud", liik="teemad") == sorted([mine.title, theirs.title])
    assert _titles(me, aasta="2025", liik="teemad") == sorted([theirs.title, closed.title])
    assert _titles(me, minu="1") == sorted([mine.title, closed.title])
    assert _titles(me, minu="1", olek="avatud") == [mine.title]


def test_the_page_shows_the_filters_and_keeps_them_in_its_links(teemad) -> None:
    me, *_ = teemad
    html = _signed_in(me).get("/otsing/", {"q": WORD, "olek": "avatud"}).content.decode()
    assert "data-search-filters" in html
    assert 'aria-current="true">Avatud <span class="segmented__count">' in html
    assert "Ainult minu teemad" in html
    # The kind chips keep the state filter, and «Kõik» is the active one.
    assert "liik=teemad&amp;olek=avatud" in html
    assert "Tühjenda filtrid" in html
    assert '<option value="2025"' in html


def test_a_filter_that_leaves_nothing_says_so(teemad) -> None:
    me, *_ = teemad
    html = _signed_in(me).get("/otsing/", {"q": WORD, "liik": "onenote"}).content.decode()
    assert "data-filtered-empty" in html
    assert "Nende filtritega vasteid ei leitud." in html


def test_a_narrowed_reference_search_stays_on_the_results(db) -> None:
    me = factories.UserFactory()
    matter = factories.MatterFactory(
        title="Viitega teema", owner=me, reference_year=2026, reference_number=880011
    )
    client = _signed_in(me)
    plain = client.get("/otsing/", {"q": matter.display_reference})
    assert plain.status_code == 302
    narrowed = client.get("/otsing/", {"q": matter.display_reference, "liik": "teemad"})
    assert narrowed.status_code == 200


def test_no_filter_page_is_unchanged(teemad) -> None:
    me, *_ = teemad
    html = _signed_in(me).get("/otsing/", {"q": WORD}).content.decode()
    assert "Tühjenda filtrid" not in html
    assert 'aria-current="true">Kõik</a>' in html


# -- L-174 --------------------------------------------------------------------


def test_the_postipoiss_import_note_is_recognised() -> None:
    assert is_import_note(
        "Postipoiss V2019-0276.\nTeema alus: Automaatne; kindlus A.\nKuupäev: kirja enda kuupäev."
    )
    assert not is_import_note("Koda ei toeta Postipoiss V2019-0276. Teema alus: muu.")
    assert not is_import_note("Arvamus pakendiaktsiisi kohta.")

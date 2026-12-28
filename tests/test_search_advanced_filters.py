"""«Täpsem otsing» on the search page (KO 28.12.2026: «i want to know which topics
have opinions sent»): the Teemad list's own filters, on the search results."""

from __future__ import annotations

import datetime as dt

import pytest
from django.http import QueryDict
from django.test import Client
from django.utils import timezone

from app.matters.models import Matter
from app.matters.register_filters import apply_register_filters
from app.search.filters import SearchFilters
from app.search.services import search_facets, search_page
from app.submissions.enums import SubmissionStatus
from tests import factories

WORD = "Pudelitagatis"


@pytest.fixture
def world(specialist, capture_evidence):
    stage = factories.StageFactory(label_et="Riigikogus")
    area = factories.PolicyAreaFactory(name_et="Jäätmed")
    sent = factories.MatterFactory(title=f"A {WORD} saadetud", owner=specialist, stage=stage)
    sent.policy_areas.add(area)
    factories.SubmissionFactory(
        matter=sent,
        title="Koja arvamus",
        status=SubmissionStatus.SENT,
        sent_at=timezone.make_aware(dt.datetime(2026, 3, 10, 12)),
        final_version=capture_evidence(sent, b"%PDF-1.4 a", "a.pdf", "application/pdf"),
    )
    drafted = factories.MatterFactory(title=f"B {WORD} mustand", owner=specialist, track="DOMESTIC")
    factories.SubmissionFactory(matter=drafted, title="Mustand")
    return specialist, sent, drafted, stage, area


def _titles(user, **params) -> list[str]:
    filters = SearchFilters.from_query({"liik": "teemad", **params})
    found = search_page(
        query=WORD,
        user=user,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(user),
    )
    assert found.total == len(found.results)
    return sorted(result.matter.title for result in found.results)


def test_each_filter_narrows_to_its_teemad(world) -> None:
    me, sent, drafted, stage, area = world
    assert _titles(me) == [sent.title, drafted.title]
    assert _titles(me, arvamus="saadetud") == [sent.title]
    assert _titles(me, arvamus="koostamisel") == [drafted.title]
    assert _titles(me, hetkeseis=stage.key) == [sent.title]
    assert _titles(me, valdkond=area.key) == [sent.title]
    assert _titles(me, menetlusliik="DOMESTIC") == [drafted.title]
    assert _titles(me, toovoit="on") == []
    assert _titles(me, joustumine="puudub") == [sent.title, drafted.title]
    # Together they narrow each other.
    assert _titles(me, arvamus="saadetud", menetlusliik="DOMESTIC") == []


def test_the_sending_day_window_includes_both_ends(world) -> None:
    me, sent, *_ = world
    assert _titles(me, saadetud_alates="2026-03-10", saadetud_kuni="2026-03-10") == [sent.title]
    assert _titles(me, saadetud_alates="2026-03-11") == []
    assert _titles(me, saadetud_kuni="2026-03-09") == []


def test_sent_means_what_it_means_on_the_teemad_list(world) -> None:
    me, *_ = world
    register, _ = apply_register_filters(
        Matter.objects.all(), me, QueryDict("arvamus=saadetud&olek=koik")
    )
    assert _titles(me, arvamus="saadetud") == sorted(m.title for m in register)


def test_the_counts_beside_the_state_follow_the_filter(world) -> None:
    me, *_ = world
    filters = SearchFilters.from_query({"liik": "teemad", "arvamus": "saadetud"})
    facets = search_facets(
        query=WORD,
        user=me,
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(me, facets=True),
    )
    assert sum(facet.rows for facet in facets) == 1


def test_parameters_round_trip_and_malformed_ones_are_no_filter() -> None:
    params = {
        "arvamus": "saadetud",
        "valdkond": "maksud",
        "saadetud_alates": "2026-01-01",
        "saadetud_kuni": "2026-02-01",
    }
    filters = SearchFilters.from_query(params)
    assert filters.active
    assert filters.advanced
    assert filters.params() == params
    junk = {"arvamus": "x'", "toovoit": "7", "menetlusliik": "?", "saadetud_alates": "31.02"}
    assert SearchFilters.from_query(junk) == SearchFilters()


def test_the_panel_is_open_only_while_it_narrows_and_the_links_keep_it(world) -> None:
    me, sent, drafted, *_ = world
    client = Client()
    client.force_login(me)
    plain = client.get("/otsing/", {"q": WORD}).content.decode()
    assert '<details class="searchadvanced" data-search-advanced>' in plain

    html = client.get("/otsing/", {"q": WORD, "arvamus": "saadetud"}).content.decode()
    assert "data-search-advanced open" in html
    assert '<option value="saadetud" selected>Saadetud</option>' in html
    assert "liik=teemad&amp;arvamus=saadetud" in html
    assert sent.title in html
    assert drafted.title not in html


def test_a_retired_key_stays_visible_as_the_chosen_value(world) -> None:
    me, *_ = world
    client = Client()
    client.force_login(me)
    html = client.get("/otsing/", {"q": WORD, "valdkond": "ammu-kadunud"}).content.decode()
    assert '<option value="ammu-kadunud" selected>' in html
    assert "data-filtered-empty" in html


def test_valdkond_and_hetkeseis_are_fetched_when_the_panel_opens(world) -> None:
    me, _sent, _drafted, stage, area = world
    client = Client()
    client.force_login(me)
    plain = client.get("/otsing/", {"q": WORD}).content.decode()
    assert 'hx-get="/otsing/valikud/"' in plain
    assert 'name="valdkond"' not in plain

    choices = client.get("/otsing/valikud/").content.decode()
    assert f'<option value="{area.key}">Jäätmed</option>' in choices
    assert f'<option value="{stage.key}">Riigikogus</option>' in choices
    assert Client().get("/otsing/valikud/").status_code == 302

    open_panel = client.get("/otsing/", {"q": WORD, "arvamus": "saadetud"}).content.decode()
    assert 'name="valdkond"' in open_panel

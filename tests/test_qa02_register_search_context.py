"""QA-02 / QA01-N4: the Teemad list keeps the typed search word in every control.

The live search swaps only the results region. The status segments and «Täpsem
otsing» sit outside it, so after typing they still carried the address the page
was loaded with: «Suletud» or «Filtreeri» dropped the word, and the segment
counts ignored it. Now each live answer brings both along out of band, and every
count is the population its link opens.

Every record here is synthetic.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs

import pytest
from django.urls import reverse
from django.utils import timezone

from app.search.indexing import indexable_matters, refresh_matters
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")
WORD = "qazwsxqaoe"
HTMX = {"HTTP_HX_REQUEST": "true"}


def indexed(matter):
    refresh_matters(indexable_matters().filter(pk=matter.pk))
    return matter


@pytest.fixture
def world(db, specialist):
    other = factories.UserFactory(display_name="Teine Jurist")
    return {
        "mine_open": indexed(
            factories.MatterFactory(owner=specialist, title=f"Sünt {WORD} minu avatud")
        ),
        "other_open": indexed(
            factories.MatterFactory(owner=other, title=f"Sünt {WORD} teise avatud")
        ),
        "closed": indexed(
            factories.MatterFactory(
                owner=specialist,
                title=f"Sünt {WORD} suletud",
                is_open=False,
                closed_at=timezone.now(),
                disposition=Disposition.COMPLETED,
            )
        ),
        "unrelated": indexed(factories.MatterFactory(owner=specialist, title="Sünt muu teema")),
        "other": other,
    }


def ids_on(response):
    return {matter.pk for matter in response.context["page"].object_list}


def segments(response):
    return {option["key"]: option for option in response.context["status_options"]}


def oob(html, element_id):
    match = re.search(rf"<[^>]+id=\"{element_id}\"[^>]*>", html)
    return match.group(0) if match else ""


def test_a_live_answer_carries_the_tabs_and_the_filter_word_out_of_band(signed_in, world):
    response = signed_in.get(REGISTER, {"q": WORD}, **HTMX)
    html = response.content.decode()

    tabs = oob(html, "teemad-olekud")
    word = oob(html, "teemad-filtri-q")
    assert 'hx-swap-oob="true"' in tabs
    assert 'hx-swap-oob="true"' in word and f'value="{WORD}"' in word
    hrefs = re.findall(r'class="segmented__option[^"]*"[^>]*href="\?([^"]+)"', html)
    assert len(hrefs) == 3
    assert all(parse_qs(href.replace("&amp;", "&"))["q"] == [WORD] for href in hrefs)


def test_the_whole_page_renders_them_in_place_not_out_of_band(signed_in, world):
    html = signed_in.get(REGISTER, {"q": WORD}).content.decode()

    assert "hx-swap-oob" not in oob(html, "teemad-olekud")
    assert "hx-swap-oob" not in oob(html, "teemad-filtri-q")
    assert html.count('id="teemad-olekud"') == 1
    assert html.count('id="teemad-filtri-q"') == 1


def test_each_count_is_the_population_its_link_opens(signed_in, world):
    response = signed_in.get(REGISTER, {"q": WORD})

    counts = {key: option["count"] for key, option in segments(response).items()}
    assert counts == {"avatud": 2, "suletud": 1, "koik": 3}
    for key, option in segments(response).items():
        opened = signed_in.get(f"{REGISTER}?{option['query']}")
        assert len(ids_on(opened)) == option["count"], key
    closed = signed_in.get(f"{REGISTER}?{segments(response)['suletud']['query']}")
    assert ids_on(closed) == {world["closed"].pk}


def test_a_search_with_a_filter_counts_and_opens_their_intersection(signed_in, world, specialist):
    response = signed_in.get(REGISTER, {"q": WORD, "vastutaja": str(specialist.pk)})

    counts = {key: option["count"] for key, option in segments(response).items()}
    assert counts == {"avatud": 1, "suletud": 1, "koik": 2}
    assert ids_on(response) == {world["mine_open"].pk}
    every = signed_in.get(f"{REGISTER}?{segments(response)['koik']['query']}")
    assert ids_on(every) == {world["mine_open"].pk, world["closed"].pk}


def test_an_empty_answer_counts_nothing_anywhere(signed_in, world):
    response = signed_in.get(REGISTER, {"q": "yyqqnothingqq"}, **HTMX)

    assert {key: option["count"] for key, option in segments(response).items()} == {
        "avatud": 0,
        "suletud": 0,
        "koik": 0,
    }


def test_without_a_search_or_filter_the_counts_are_the_whole_register(signed_in, world):
    response = signed_in.get(REGISTER)

    counts = {key: option["count"] for key, option in segments(response).items()}
    assert counts == {"avatud": 3, "suletud": 1, "koik": 4}


def test_a_tab_and_the_page_size_start_the_new_population_on_its_first_page(signed_in, world):
    response = signed_in.get(REGISTER, {"q": WORD, "leht": "2", "olek": "koik"})

    for option in segments(response).values():
        query = parse_qs(option["query"])
        assert query["q"] == [WORD] and "leht" not in query
    for option in response.context["page_size_options"]:
        query = parse_qs(option["query"])
        assert query["q"] == [WORD] and "leht" not in query


def test_clearing_only_the_word_keeps_the_other_filters(signed_in, world, specialist):
    response = signed_in.get(REGISTER, {"q": WORD, "vastutaja": str(specialist.pk)})

    cleared = parse_qs(response.context["cleared_search_query"])
    assert "q" not in cleared
    assert cleared["vastutaja"] == [str(specialist.pk)]


def test_a_newer_keystroke_cancels_the_older_answer(signed_in, world):
    html = signed_in.get(REGISTER).content.decode()

    form = re.search(r'<form class="registersearch".*?>', html, re.S).group(0)
    assert 'hx-sync="this:replace"' in form

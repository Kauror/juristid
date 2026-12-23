"""Search typing aids (KO 17.12.2026): minus words exclude every form and
their Teema, a lone bill mark opens its one Teema, a Teema's own hit shows
where it matched, and the header suggestions put open Teemad first.

Every record here is synthetic.
"""

from __future__ import annotations

import json

import pytest
from django.test import Client
from django.urls import reverse

from app.matters.closure_services import close_matter
from app.search.indexing import rebuild_all
from app.search.models import SearchSourceKind
from app.search.services import (
    _excluded_root,
    is_bill_mark_only,
    matching_matter_ids,
    search_documents,
    search_matters,
)
from tests import factories

pytestmark = pytest.mark.django_db

SEARCH = reverse("search:search")
SUGGEST = reverse("search:suggestions")


def _ids(query, user):
    return {row["matter_id"] for row in matching_matter_ids(query=query, user=user)}


def _detail(matter):
    return reverse("matters:matter_detail", kwargs={"pk": matter.pk})


# -- minus words -----------------------------------------------------------------


@pytest.fixture
def taxes(db):
    found = {
        "maks": factories.MatterFactory(title="Sünteetiline maks kõrgemaks"),
        "maksud": factories.MatterFactory(title="Sünteetiline maksud ja tasud"),
        "maksude": factories.MatterFactory(title="Sünteetiline maksude muudatus"),
        "maksu": factories.MatterFactory(title="Sünteetiline maksu eelnõu"),
        "other": factories.MatterFactory(title="Sünteetiline muu eelnõu"),
    }
    # A Teema whose title holds the word, and a record of it that does not.
    factories.EntryFactory(matter=found["maksu"], body="Sünteetiline märge koosolekust")
    rebuild_all()
    return found


@pytest.mark.parametrize(
    "query",
    [
        "Sünteetiline -maks",
        "Sünteetiline -maksu",
        "Sünteetiline -maksude",
        "Sünteetiline -Maks",
    ],
)
def test_a_minus_word_excludes_every_form_of_it(query, taxes, specialist):
    assert _ids(query, specialist) == {taxes["other"].pk}


def test_a_quoted_minus_word_excludes_that_word_only(db, specialist):
    tax = factories.MatterFactory(title="Sünteetiline maks kõrgemaks")
    maximum = factories.MatterFactory(title="Sünteetiline maksimaalne määr")
    rebuild_all()

    assert maximum.pk not in _ids("Sünteetiline -maks", specialist)
    found = _ids('Sünteetiline -"maks"', specialist)
    assert tax.pk not in found
    assert maximum.pk in found


def test_a_minus_word_excludes_its_teema_with_every_record_of_it(taxes, specialist):
    rows = search_documents(query="Sünteetiline -maks", user=specialist)
    assert not rows.filter(matter=taxes["maksu"]).exists()
    # The entry alone matches «Sünteetiline» and holds no «maks».
    assert (
        search_documents(query="Sünteetiline koosolekust", user=specialist)
        .filter(matter=taxes["maksu"], source_kind=SearchSourceKind.ENTRY)
        .exists()
    )


def test_without_the_minus_every_form_is_found(taxes, specialist):
    assert _ids("Sünteetiline", specialist) == {matter.pk for matter in taxes.values()}


@pytest.mark.parametrize(
    ("word", "root"),
    [
        ("maksude", "maks"),
        ("maksu", "maks"),
        ("Maks", "maks"),
        ("maks", "maks"),
        # Never under four letters: the word is kept whole.
        ("tee", "tee"),
        ("teed", "teed"),
        ("ema", "ema"),
    ],
)
def test_the_excluded_root_keeps_at_least_four_letters(word, root):
    assert _excluded_root(word) == root


def test_a_short_minus_word_excludes_only_itself(db, specialist):
    road = factories.MatterFactory(title="Sünteetiline tee ehitus")
    service = factories.MatterFactory(title="Sünteetiline teenus riigile")
    tea = factories.MatterFactory(title="Sünteetiline teemaa kord")
    rebuild_all()

    found = _ids("Sünteetiline -tee", specialist)

    assert road.pk not in found
    # A three-letter word is not a prefix: «teenus» and «teemaa» stay.
    assert {service.pk, tea.pk} <= found


# -- a bill mark opens its one Teema ---------------------------------------------


@pytest.fixture
def bill(db):
    matter = factories.MatterFactory(title="Sünteetilise seaduse muutmise eelnõu 1124 SE")
    factories.EntryFactory(matter=matter, body="Sünteetiline märge: 1124 SE menetluses")
    rebuild_all()
    return matter


@pytest.mark.parametrize("query", ["1124 SE", "1124SE", "1124 se", "1124-SE"])
def test_a_bill_mark_with_one_teema_opens_it(query, bill, client, specialist):
    client.force_login(specialist)
    response = client.get(SEARCH, {"q": query})
    assert response.status_code == 302
    assert response["Location"] == _detail(bill)


def test_a_bill_mark_opens_it_from_the_flat_list_too(bill, client, specialist):
    client.force_login(specialist)
    response = client.get(SEARCH, {"q": "1124 SE", "ruhmita": "ei"})
    assert response.status_code == 302
    assert response["Location"] == _detail(bill)


def test_a_bill_mark_in_two_teemad_shows_the_results(bill, client, specialist):
    other = factories.MatterFactory(title="Sünteetiline arvamus eelnõu 1124 SE kohta")
    rebuild_all()
    client.force_login(specialist)

    response = client.get(SEARCH, {"q": "1124 SE"})

    assert response.status_code == 200
    assert {g["matter"].pk for g in response.context["groups"]} == {bill.pk, other.pk}


def test_a_bill_mark_with_no_teema_shows_the_empty_page(db, client, specialist):
    client.force_login(specialist)
    response = client.get(SEARCH, {"q": "9999 SE"})
    assert response.status_code == 200
    assert response.context["result_count"] == 0


def test_a_narrowed_bill_mark_search_stays_on_the_page(bill, client, specialist):
    client.force_login(specialist)
    response = client.get(SEARCH, {"q": "1124 SE", "olek": "avatud"})
    assert response.status_code == 200


def test_other_words_beside_the_mark_do_not_jump(bill, client, specialist):
    client.force_login(specialist)
    response = client.get(SEARCH, {"q": "eelnõu 1124 SE"})
    assert response.status_code == 200


def test_an_outsider_is_never_sent_to_a_teema(bill, client, administrator):
    client.force_login(administrator)
    response = client.get(SEARCH, {"q": "1124 SE"})
    assert response.status_code == 200
    assert response.context["result_count"] == 0
    assert str(bill.pk) not in response.content.decode()


def test_is_bill_mark_only():
    assert is_bill_mark_only("1124 SE")
    assert is_bill_mark_only(" 1124SE ")
    assert is_bill_mark_only("21 oe")
    assert not is_bill_mark_only("eelnõu 1124 SE")
    assert not is_bill_mark_only("12345 SE")
    assert not is_bill_mark_only("2026_184")


# -- a Teema's own hit shows where it matched ------------------------------------


def _group_snippet(html: str) -> str:
    _head, _, rest = html.partition("data-search-group>")
    assert rest, "no group on the page"
    _, _, snippet = rest.partition('class="result__snippet">')
    return snippet.partition("</span>")[0]


def test_a_teema_matched_only_by_its_title_repeats_no_title_excerpt(db, specialist):
    factories.MatterFactory(title="Sünteetiline pudelitagatise kord")
    rebuild_all()
    client = Client()
    client.force_login(specialist)

    html = client.get(SEARCH, {"q": "pudelitagatise"}).content.decode()

    assert "<mark>pudelitagatise</mark>" not in _group_snippet(html)


def test_a_teema_matched_by_its_description_marks_the_description(db, specialist):
    factories.MatterFactory(
        title="Sünteetiline kord",
        brief_summary="Sünteetiline kirjeldus räägib pakendiettevõtjatest ja nende kohustustest.",
    )
    rebuild_all()
    client = Client()
    client.force_login(specialist)

    html = client.get(SEARCH, {"q": "pakendiettevõtjatest"}).content.decode()

    snippet = _group_snippet(html)
    assert "<mark>pakendiettevõtjatest</mark>" in snippet
    assert "kirjeldus" in snippet


# -- header suggestions: open Teemad first ---------------------------------------


def test_suggestions_put_open_teemad_before_closed_ones(db, specialist):
    closed = factories.MatterFactory(title="Sünteetiline Kalevipoeg", owner=specialist)
    open_one = factories.MatterFactory(title="Sünteetiline Kalevipoeg ja Linda", owner=specialist)
    close_matter(matter=closed, disposition="COMPLETED", actor=specialist)
    rebuild_all()
    # Ranked alone, the closed one's exact title comes first.
    ranked = search_matters(query="Sünteetiline Kalevipoeg", user=specialist)
    assert [r.matter.pk for r in ranked] == [closed.pk, open_one.pk]
    client = Client()
    client.force_login(specialist)

    suggested = json.loads(client.get(SUGGEST, {"q": "Sünteetiline Kalevipoeg"}).content)

    assert [row["title"] for row in suggested["results"]] == [open_one.title, closed.title]

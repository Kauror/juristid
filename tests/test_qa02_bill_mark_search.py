"""QA-02 / F-01: a Riigikogu bill mark finds its Teema however it is typed.

`837 SE`, `837-SE` and `837 se` found the Teema whose title carries «837 SE»;
`837SE` found nothing, because PostgreSQL's parser reads it as one token
(`837se`). The query side now reads a compact mark as the spaced one, a spaced
mark also reaches a title that wrote it compact, and a query that is nothing but
a bill mark is answered exactly: its neighbour «838 SE» is no near match of it.
No stored projection changes (no `INDEX_VERSION` bump, no rebuild).

Every record here is synthetic.
"""

from __future__ import annotations

import json

import pytest
from django.urls import reverse

from app.search.indexing import indexable_matters, refresh_matters
from app.search.services import (
    bill_marks_spaced,
    matching_matter_ids,
    search_documents,
    search_matters,
)
from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")
NBSP = " "


def indexed(matter):
    refresh_matters(indexable_matters().filter(pk=matter.pk))
    return matter


@pytest.fixture
def bills(db):
    return {
        "se": indexed(factories.MatterFactory(title="Sünteetilise seaduse muutmise eelnõu 837 SE")),
        "neighbour": indexed(
            factories.MatterFactory(title="Sünteetilise teise seaduse eelnõu 838 SE")
        ),
        "oe": indexed(factories.MatterFactory(title="Sünteetilise otsuse eelnõu 21 OE")),
        "compact": indexed(factories.MatterFactory(title="Sünteetiline vana kirjapilt 1082SE")),
        "unrelated": indexed(
            factories.MatterFactory(title="Sünteetiline 837 lehekülge, ilma märgita")
        ),
    }


def ids(query, user):
    return {row["matter_id"] for row in matching_matter_ids(query=query, user=user)}


@pytest.mark.parametrize("query", ["837SE", "837 SE", "837-SE", "837 se", f"837{NBSP}SE", "837se"])
def test_every_spelling_of_one_bill_mark_finds_exactly_that_teema(query, bills, specialist):
    assert ids(query, specialist) == {bills["se"].pk}


@pytest.mark.parametrize("query", ["21OE", "21 OE", "21-oe"])
def test_other_bill_types_are_read_the_same_way(query, bills, specialist):
    assert ids(query, specialist) == {bills["oe"].pk}


@pytest.mark.parametrize("query", ["1082 SE", "1082SE", "1082-SE"])
def test_a_title_that_wrote_the_mark_compact_is_found_either_way(query, bills, specialist):
    assert ids(query, specialist) == {bills["compact"].pk}


def test_the_neighbouring_bill_is_not_a_near_match(bills, specialist):
    found = search_matters(query="837SE", user=specialist)

    assert [result.matter.pk for result in found] == [bills["se"].pk]
    assert bills["neighbour"].pk not in ids("837 SE", specialist)


def test_the_rewrite_is_narrow():
    assert bill_marks_spaced("837SE") == "837 SE"
    assert bill_marks_spaced("eelnõu 837se ja 21OE") == "eelnõu 837 se ja 21 OE"
    # Not a mark: five digits, a letter before the digits, a longer word, an exclusion.
    for untouched in ("12345SE", "A837SE", "837SEX", "-837SE", "2026_123", "J-2026-001"):
        assert bill_marks_spaced(untouched) == untouched


def test_a_mark_inside_other_words_still_ranks_and_filters_as_before(bills, specialist):
    # Plain words around the mark keep the ordinary tiers, fuzzy included: the
    # compact spelling answers exactly what the spaced one does, best first.
    assert ids("seaduse 837SE", specialist) == ids("seaduse 837 SE", specialist)
    assert bills["se"].pk in ids("seaduse 837SE", specialist)
    best = search_documents(query="seaduse 837SE", user=specialist).first()
    assert best.matter_id == bills["se"].pk
    # A quoted phrase holding the compact mark is the spaced phrase.
    assert ids('"eelnõu 837SE"', specialist) == ids('"eelnõu 837 SE"', specialist)
    phrase = search_documents(query='"eelnõu 837SE"', user=specialist).first()
    assert phrase.matter_id == bills["se"].pk
    # An excluded word still excludes.
    assert bills["neighbour"].pk not in ids("Sünteetilise -teise", specialist)
    # An exact title still ranks as the exact title.
    top = search_documents(query=bills["se"].title, user=specialist).first()
    assert top.matter_id == bills["se"].pk


def test_the_teemad_list_reads_the_compact_mark_with_its_filters(bills, client, specialist):
    client.force_login(specialist)

    open_now = client.get(REGISTER, {"q": "837SE", "olek": "koik"})
    closed = client.get(REGISTER, {"q": "837SE", "olek": "suletud"})

    assert [m.pk for m in open_now.context["page"].object_list] == [bills["se"].pk]
    assert list(closed.context["page"].object_list) == []


def test_the_global_search_and_the_header_suggestions_find_it(bills, client, specialist):
    client.force_login(specialist)

    page = client.get(reverse("search:search"), {"q": "837SE"})
    suggested = json.loads(client.get(reverse("search:suggestions"), {"q": "837SE"}).content)

    assert {row["result"].matter.pk for row in page.context["rows"]} == {bills["se"].pk}
    assert [row["title"] for row in suggested["results"]] == [bills["se"].title]

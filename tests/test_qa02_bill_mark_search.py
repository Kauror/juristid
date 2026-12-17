"""QA-02 / F-01: a Riigikogu bill mark finds its Teema however it is typed.

`837 SE`, `837-SE` and `837 se` found the Teema whose title carries «837 SE»;
`837SE` found nothing, because PostgreSQL's parser reads it as one token
(`837se`). The query side now reads a compact mark as the spaced one. A query
that is nothing but a bill mark is answered as that mark, exactly: the number
immediately followed by the type, or the compact token — not its neighbour
«838 SE», not «1837 SE», not «837 … SE» apart. A mark among other words, in a
quoted phrase or beside an exclusion keeps the spaced spelling's ordinary
semantics (QA-02 review A1). No stored projection changes (no `INDEX_VERSION`
bump, no rebuild).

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
        # The number and the type, but not the mark: apart, or a longer number.
        "apart": indexed(factories.MatterFactory(title="Sünteetiline 837 lehekülge, SE lisa")),
        "longer": indexed(factories.MatterFactory(title="Sünteetiline arhiiv 1837 SE")),
        "longer_end": indexed(factories.MatterFactory(title="Sünteetiline arhiiv 8370 SE")),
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


# --- QA-02 review A1: negative controls -------------------------------------


@pytest.mark.parametrize("query", ['"eelnõu 1082SE"', '"vana eelnõu 1082SE"', '"eelnõu 1082 SE"'])
def test_a_compact_mark_alone_does_not_satisfy_a_longer_quoted_phrase(query, bills, specialist):
    # «…kirjapilt 1082SE» carries the mark but not «eelnõu» before it: the
    # phrase asks for both, adjacent, and the mark alone is not the phrase.
    assert bills["compact"].pk not in ids(query, specialist)


def test_a_quoted_phrase_needs_its_words_not_only_its_mark(bills, specialist):
    # Whatever a quoted phrase reached with the spaced mark, it reaches with
    # the compact one — and a row holding only the compact mark is not it.
    for words in ("seaduse", "eelnõu", "vana kirjapilt"):
        compact, spaced = f'"{words} 837SE"', f'"{words} 837 SE"'
        assert ids(compact, specialist) == ids(spaced, specialist), compact
    assert bills["compact"].pk not in ids('"seaduse 837SE"', specialist)


def test_several_marks_and_words_keep_their_ordinary_semantics(bills, specialist):
    # Every word of a query is required: no Teema is both 837 SE and 21 OE,
    # and the compact spelling does not turn that AND into an OR.
    for compact, spaced in (
        ("837SE 21OE", "837 SE 21 OE"),
        ("eelnõu 837SE 21OE", "eelnõu 837 SE 21 OE"),
        ("otsuse 21OE", "otsuse 21 OE"),
    ):
        assert ids(compact, specialist) == ids(spaced, specialist), compact
    assert bills["se"].pk not in ids("837SE 21OE", specialist)
    assert bills["oe"].pk not in ids("837SE 21OE", specialist)
    assert bills["oe"].pk in ids("otsuse 21OE", specialist)


def test_an_excluded_word_stays_excluded_beside_a_mark(bills, specialist):
    assert bills["se"].pk not in ids("837SE -muutmise", specialist)
    assert ids("837SE -muutmise", specialist) == ids("837 SE -muutmise", specialist)
    assert bills["neighbour"].pk not in ids("eelnõu -teise", specialist)
    # An excluded compact mark excludes what it always excluded.
    assert bill_marks_spaced("eelnõu -837SE") == "eelnõu -837SE"


@pytest.mark.parametrize("query", ["837 SE", "837SE", "837-SE"])
def test_a_mark_is_not_a_substring_of_a_longer_number(query, bills, specialist):
    found = ids(query, specialist)

    assert bills["longer"].pk not in found  # «1837 SE»
    assert bills["longer_end"].pk not in found  # «8370 SE»
    assert found == {bills["se"].pk}


@pytest.mark.parametrize("query", ["837 SE", "837SE", "837 se"])
def test_a_mark_needs_the_number_immediately_followed_by_its_type(query, bills, specialist):
    # «837 lehekülge, SE lisa» holds 837 and SE, but not the mark 837 SE.
    assert bills["apart"].pk not in ids(query, specialist)
    assert bills["unrelated"].pk not in ids(query, specialist)
    assert [r.matter.pk for r in search_matters(query=query, user=specialist)] == [bills["se"].pk]


def test_the_teemad_list_reads_the_compact_mark_with_its_filters(bills, client, specialist):
    client.force_login(specialist)

    open_now = client.get(REGISTER, {"q": "837SE", "olek": "koik"})
    closed = client.get(REGISTER, {"q": "837SE", "olek": "suletud"})

    assert [m.pk for m in open_now.context["page"].object_list] == [bills["se"].pk]
    assert list(closed.context["page"].object_list) == []


def test_the_global_search_and_the_header_suggestions_find_it(bills, client, specialist):
    client.force_login(specialist)

    page = client.get(reverse("search:search"), {"q": "837SE"})
    flat = client.get(reverse("search:search"), {"q": "837SE", "liik": "teemad"})
    suggested = json.loads(client.get(reverse("search:suggestions"), {"q": "837SE"}).content)

    # One Teema: the page opens it (KO 17.12.2026); narrowed, it lists it.
    assert page.status_code == 302
    assert page["Location"] == reverse("matters:matter_detail", kwargs={"pk": bills["se"].pk})
    assert {row["result"].matter.pk for row in flat.context["rows"]} == {bills["se"].pk}
    assert [row["title"] for row in suggested["results"]] == [bills["se"].title]

"""A query means the same however its quotes, letters and numbers were typed."""

from __future__ import annotations

import unicodedata

import pytest

from app.search.indexing import indexable_matters, refresh_matters
from app.search.services import clean_query, search_documents
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def titled(db):
    def make(*titles: str) -> None:
        for title in titles:
            matter = factories.MatterFactory(title=title)
            refresh_matters(indexable_matters().filter(pk=matter.pk))

    return make


@pytest.fixture
def found(specialist):
    def run(query: str) -> list[str]:
        rows = search_documents(query=query, user=specialist)
        return list(dict.fromkeys(rows.values_list("matter__title", flat=True)))

    return run


def test_a_word_typed_with_separate_dots_is_the_same_word(titled, found) -> None:
    titled("Tööõiguse ülevaade")
    apart = unicodedata.normalize("NFD", "ülevaade")
    assert apart != "ülevaade"
    assert clean_query(apart) == "ülevaade"
    assert found(apart) == ["Tööõiguse ülevaade"]


@pytest.mark.parametrize("opening, closing", ["„“", "„”", "“”", "«»", '""'])
def test_every_kind_of_quotes_asks_for_the_exact_phrase(titled, found, opening, closing) -> None:
    titled("Töölepingu seaduse muutmine", "Seaduse muutmine ja töölepingu vorm")
    assert found(f"{opening}töölepingu seaduse{closing}") == ["Töölepingu seaduse muutmine"]


def test_a_title_with_its_own_quotes_is_still_found_as_written(titled, found) -> None:
    titled("Eelnõu „Riigi eelarve“ seletuskiri", "Riigi eelarve eelnõu seletuskiri")
    assert found("Eelnõu „Riigi eelarve“ seletuskiri")[0] == "Eelnõu „Riigi eelarve“ seletuskiri"


def test_an_excluded_phrase_is_excluded_as_a_phrase(titled, found) -> None:
    titled("Töölepingu seaduse muutmine", "Võlaõigusseaduse muutmine", "Liiklusseaduse muutmine")
    titled("Muutmine: seaduse tekst ja töölepingu vorm")
    kept = found('muutmine -"töölepingu seaduse"')
    assert "Töölepingu seaduse muutmine" not in kept
    assert "Muutmine: seaduse tekst ja töölepingu vorm" in kept
    assert found("muutmine -„töölepingu seaduse“") == kept

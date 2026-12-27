"""The letters' search reads what is typed the way the main search does."""

from __future__ import annotations

import unicodedata

import pytest

from app.legacy_import.opinion_search import ArchiveFilters, rebuild_archive_index, search_archive
from tests.test_opinion_archive_search import hold

pytestmark = pytest.mark.django_db


@pytest.fixture
def letters(db):
    together = hold(sha="b" * 64, title="Esimene", body="Koda toetab tasuta ühistransporti.")
    hold(sha="c" * 64, title="Teine", body="Ühistransporti ei toeta me tasuta.")
    rebuild_archive_index()
    return together


def _found(reader, query: str) -> list:
    rows = search_archive(user=reader, filters=ArchiveFilters(query=query))
    return [row.binary_id for row in rows]


@pytest.mark.parametrize("quoted", ['"{}"', "„{}“", "„{}”", "“{}”", "«{}»"])
def test_quotation_marks_of_any_kind_make_a_phrase(letters, reader, quoted) -> None:
    assert _found(reader, quoted.format("tasuta ühistransporti")) == [letters.pk]


def test_letters_pasted_in_two_parts_are_the_same_letters(letters, reader) -> None:
    apart = unicodedata.normalize("NFD", "ühistransporti")
    assert apart != "ühistransporti"
    assert len(_found(reader, apart)) == 2


def test_a_character_that_cannot_be_typed_is_no_error(letters, reader) -> None:
    assert len(_found(reader, "tasuta\x00")) == 2
    assert _found(reader, "\x00") == []

"""A whole question to `search` / `search_everything` falls back to its content words.

Every word of a query must match. ChatGPT often sends the question itself
(«Mida koda arvas pakendiaktsiisi kohta?»), and «mida», «koda», «arvas» are in
no Teema, so 8 of its first 25 searches (11.12.2026) found nothing. The first
ask is unchanged; only a query that found nothing is retried on its content
words, any of them, and `search_everything` says that it did.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.mcp_server import readers
from app.mcp_server.readers import relaxed_term
from app.search.indexing import rebuild_all
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("Mida koda arvas pakendiaktsiisi kohta?", "pakendiaktsiisi"),
        (
            "Mis oli koja seisukoht maamaksu ja maksuvõlgade kohta",
            "maamaksu or maksuvõlgade",
        ),
        ("pakendiaktsiis", None),
        ("Mida koda arvas?", None),
        ('"maamaksu seadus" kohta', None),
        ("maamaks or pakend", None),
        ("maamaks -tulumaks kohta", None),
    ],
)
def test_the_retry_keeps_only_the_content_words(term: str, expected: str | None) -> None:
    assert relaxed_term(term) == expected


@pytest.fixture
def world(specialist) -> dict[str, Any]:
    excise = factories.MatterFactory(owner=specialist, title="Pakendiaktsiisi seaduse muutmine")
    land = factories.MatterFactory(owner=specialist, title="Maamaksuseaduse muutmise eelnõu")
    rebuild_all()
    return {"excise": excise, "land": land}


def test_search_answers_a_whole_question(world, specialist) -> None:
    answer = readers.search_results(specialist, "Mida koda arvas pakendiaktsiisi kohta?")
    assert answer["results"][0]["id"] == f"matter:{world['excise'].pk}"


def test_search_keeps_a_keyword_query_as_it_was(world, specialist) -> None:
    answer = readers.search_results(specialist, "pakendiaktsiisi")
    assert [row["id"] for row in answer["results"]] == [f"matter:{world['excise'].pk}"]


def test_search_everything_retries_and_says_so(world, specialist) -> None:
    answer = readers.search_everything(specialist, "Mis oli koja seisukoht maamaksu kohta?")
    assert answer["relaxed_from"] == "Mis oli koja seisukoht maamaksu kohta?"
    assert "any of its content words" in answer["relaxed_note"]
    assert answer["query"] == "maamaksu"
    assert str(world["land"].pk) in json_of(answer["results"])


def test_search_everything_does_not_retry_a_query_that_matched(world, specialist) -> None:
    answer = readers.search_everything(specialist, "maamaksu")
    assert "relaxed_from" not in answer
    assert answer["total"] >= 1


def test_nothing_to_relax_stays_empty(world, specialist) -> None:
    answer = readers.search_everything(specialist, "Mida koda arvas?")
    assert answer["total"] == 0
    assert "relaxed_from" not in answer


def json_of(value: Any) -> str:
    import json

    return json.dumps(value, default=str)

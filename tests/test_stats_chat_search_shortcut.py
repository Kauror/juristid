"""«Küsi andmetelt: …» above the search results (KO 17.12.2026).

A query that reads as a question is offered to «Küsi andmetelt» with the
question filled in — only to whoever sees «Küsi» in the menu, by the same
check (`app.stats_chat.access.may_ask`).

Every record here is synthetic.
"""

from __future__ import annotations

from urllib.parse import urlencode

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.search.views import looks_like_question
from app.stats_chat import access
from app.stats_chat.enums import Audience
from tests import factories
from tests.search_statements import reads

pytestmark = pytest.mark.django_db

SEARCH = reverse("search:search")
QUESTION = "Mitu arvamust saatis koda 2026?"
#: tests/test_search_page_one_pass.py's budget for the search view.
SEARCH_QUERY_BUDGET = 10


@pytest.fixture
def kusi_on(settings):
    settings.STATS_CHAT_ENABLED = True
    return settings


def _allow(*users, audience=Audience.LISTED):
    row = access.current_settings()
    row.audience = audience
    row.save()
    row.people.set(users)
    return row


def _ask_link(query: str) -> str:
    return f"{reverse('stats_chat:ask')}?{urlencode({'kysimus': query})}"


@pytest.mark.parametrize(
    "query",
    [
        QUESTION,
        "arvamused 2026?",
        "kes vastutab pakendiseaduse eest",
        "Kui palju arvamusi saadeti",
        "Kas eelnõu jõustus",
        "millised teemad on avatud",
    ],
)
def test_a_question_is_offered_to_kusi(query, kusi_on, client, specialist):
    _allow(specialist)
    client.force_login(specialist)

    response = client.get(SEARCH, {"q": query})

    html = response.content.decode()
    assert response.context["ask_url"] == _ask_link(query)
    assert "data-ask-shortcut" in html
    assert "Küsi andmetelt: " in html


def test_the_line_is_there_beside_results_too(kusi_on, client, specialist):
    _allow(specialist)
    factories.MatterFactory(title="Sünteetiline arvamus pakendiseaduse kohta")
    client.force_login(specialist)

    grouped = client.get(SEARCH, {"q": "mis arvamus"})
    flat = client.get(SEARCH, {"q": "mis arvamus", "ruhmita": "ei"})

    assert grouped.context["ask_url"] == _ask_link("mis arvamus")
    assert flat.context["ask_url"] == _ask_link("mis arvamus")


@pytest.mark.parametrize("query", ["pakendiseadus", "arvamused 2026", "kuskil", "miski"])
def test_a_plain_search_is_not_offered(query, kusi_on, client, specialist):
    _allow(specialist)
    client.force_login(specialist)

    response = client.get(SEARCH, {"q": query})

    assert response.context["ask_url"] == ""
    assert "data-ask-shortcut" not in response.content.decode()


def test_someone_who_may_not_ask_is_not_offered(kusi_on, client, specialist, other_specialist):
    _allow(other_specialist)
    client.force_login(specialist)

    response = client.get(SEARCH, {"q": QUESTION})

    assert response.context["ask_url"] == ""
    assert "Küsi andmetelt" not in response.content.decode()


def test_nobody_is_offered_while_kusi_is_off(settings, client, specialist):
    settings.STATS_CHAT_ENABLED = False
    _allow(specialist, audience=Audience.EVERYONE)
    client.force_login(specialist)

    response = client.get(SEARCH, {"q": QUESTION})

    assert "data-ask-shortcut" not in response.content.decode()


def test_the_kusi_page_starts_with_the_question_filled_in(kusi_on, client, specialist):
    _allow(specialist)
    client.force_login(specialist)

    html = client.get(_ask_link(QUESTION)).content.decode()

    assert f">{QUESTION}</textarea>" in html


def test_a_question_costs_no_more_reads_than_a_plain_search(kusi_on, client, specialist):
    """The menu asks `may_ask` once a page; the line above the results reuses its answer."""
    _allow(specialist)
    factories.MatterFactory(title="Sünteetiline arvamus pakendiseaduse kohta")
    client.force_login(specialist)

    with CaptureQueriesContext(connection) as plain:
        client.get(SEARCH, {"q": "arvamus"})
    with CaptureQueriesContext(connection) as question:
        response = client.get(SEARCH, {"q": "mis arvamus?"})

    assert response.context["ask_url"]
    # The menu's own: the settings row and «is this person listed».
    assert len(reads(plain)) <= SEARCH_QUERY_BUDGET + 2
    assert len(reads(question)) <= len(reads(plain))


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mis on pakendiseadus", True),
        ("MIDA koda ütles?", True),
        ("Millal jõustub", True),
        ("kus on eelnõu", True),
        ("miks", True),
        ("kuidas, kas ja millal", True),
        ("milline teema", True),
        ("kui palju", True),
        ("pakendiseadus?", True),
        ("kui teema", False),
        ("misjärel", False),
        ("pakendiseadus", False),
        ("1124 SE", False),
        ("", False),
    ],
)
def test_looks_like_question(query, expected):
    assert looks_like_question(query) is expected

"""The header's «is there more» question reads the indexes, not every row's vectors.

For a word few records hold the planner expected a row early and read the whole
projection to find none: two seconds over 107,000 synthetic rows, 8 ms this way.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.urls import reverse

from app.search import views
from tests import search_corpus

pytestmark = pytest.mark.django_db


def _settings() -> tuple[str, str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('enable_seqscan'), current_setting('enable_indexscan')"
        )
        return cursor.fetchone()


@pytest.fixture
def corpus(db):
    return search_corpus.build()


def test_the_question_is_planned_through_the_indexes(corpus, monkeypatch) -> None:
    seen = []
    ask = views.search_documents

    def asked(**kwargs):
        seen.append(_settings())
        return ask(**kwargs)

    monkeypatch.setattr(views, "search_documents", asked)
    assert views._other_kinds_match("xylofonimängija", corpus.specialist) is False
    assert views._other_kinds_match("zqxmärkmesisu", corpus.specialist) is True
    assert seen == [("off", "off")] * 2
    assert _settings() == ("on", "on")


def test_the_dropdown_still_says_whether_there_is_more(client, corpus) -> None:
    client.force_login(corpus.specialist)
    for word, more in (("xylofonimängija", False), ("zqxmärkmesisu", True)):
        answer = client.get(reverse("search:suggestions"), {"q": word}).json()
        assert answer["results"] == [] and answer["has_more"] is more

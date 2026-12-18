"""«Küsi» tool calls are served from the kept opinion facts (QA w3-04).

Every tool runs inside an atomic block for its statement timeout; the facts
cache used to stand aside in any atomic block, so each call read the whole
register again.
"""

from __future__ import annotations

import pytest

from app.reporting import opinions
from tests import search_corpus
from tests.test_reporting_facts_cache_reuse import counted_reads

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture
def no_id_limit(monkeypatch):
    """The test register is small: let every narrowed set count as a large one."""
    monkeypatch.setattr(opinions, "SCOPE_BY_ID_LIMIT", 0)


def test_kusi_tool_calls_are_served_from_the_cache(monkeypatch, no_id_limit):
    """«Küsi» runs every tool inside an atomic block that writes nothing (QA w3-04)."""
    from app.stats_chat import tools

    corpus = search_corpus.build()
    head = search_corpus.personas(corpus)["department_head"]
    reads = counted_reads(monkeypatch)
    first = tools.run(head, "get_opinion_statistics", {})
    built = len(reads)
    second = tools.run(head, "get_opinion_statistics", {})
    assert first.outcome == second.outcome == "ok", (first.error, second.error)
    assert second.result == first.result
    assert built > 0
    assert len(reads) == built

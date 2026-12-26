"""The opinion-facts cache: never stale, guarded table by table (speed review 2026-12-15).

`app.reporting.facts_cache` keeps `matter_facts(user)` and `opinion_facts(user)`
while the change log `reporting/0006` says nothing they read has changed. Held
here:

* **Every table the two functions read has the change trigger.** The tables are
  taken from the statements the functions actually issue, for every persona of
  the search corpus, restricted Teemad included. A table added to them later
  without a trigger fails this test, which is what keeps the cache honest.
* **A write to any of those tables moves the version**, and a write is seen by
  the next read: a sent opinion, a renamed Teema, a new legal instrument.
* **A kept answer is the answer the database gives.**
* **A transaction that has written does not use the cache**, and the cache is
  off when `REPORTING_FACTS_CACHE` is.
"""

from __future__ import annotations

import re

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from app.core.authorization import without_restricted
from app.core.enums import Visibility
from app.reporting import facts_cache, opinions
from tests import factories, search_corpus


def _tables_read(user) -> set[str]:
    with CaptureQueriesContext(connection) as captured:
        whole = opinions._matter_facts(user)
        opinions._opinion_facts(user, whole)
        opinions._declined_facts(user, whole)
        opinions._matter_deadlines(user, whole)
    found: set[str] = set()
    for query in captured.captured_queries:
        found |= set(re.findall(r'(?:FROM|JOIN)\s+"(\w+)"', query["sql"]))
    return found


def _guarded() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "WHERE NOT t.tgisinternal AND t.tgenabled = 'O' "
            "AND p.proname = 'reporting_facts_changed'"
        )
        return {row[0] for row in cursor.fetchall()}


@pytest.mark.django_db
def test_every_table_the_facts_read_moves_the_version():
    corpus = search_corpus.build()
    read: set[str] = set()
    for user in search_corpus.personas(corpus).values():
        read |= _tables_read(user)
    assert "matters_matter" in read and "submissions_submission" in read, read
    missing = sorted(read - _guarded())
    assert not missing, f"tables the opinion facts read without the change trigger: {missing}"


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_kept_answer_is_the_databases_and_a_write_is_seen_next():
    corpus = search_corpus.build()
    user = corpus.specialist
    first = opinions.matter_facts(user)
    assert first == opinions._matter_facts(user)
    before = facts_cache.version()
    assert before is not None

    # Kept: the second call does not read the matters again.
    with CaptureQueriesContext(connection) as captured:
        again = opinions.matter_facts(user)
    assert again == first
    assert not any('FROM "matters_matter"' in q["sql"] for q in captured.captured_queries)

    # A write to a read table moves the version, and the next read sees it.
    matter = next(iter(first.values()))
    from app.matters.models import Matter

    Matter.objects.filter(pk=matter.matter_id).update(title="Uus pealkiri vahemälu testiks")
    after = facts_cache.version()
    assert after != before
    assert opinions.matter_facts(user)[matter.matter_id].title == "Uus pealkiri vahemälu testiks"


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_the_opinions_follow_every_write():
    corpus = search_corpus.build()
    user = corpus.specialist
    kept = opinions.opinion_facts(user)
    assert kept == opinions._opinion_facts(user)
    from app.submissions.models import Submission

    Submission.objects.all().delete()
    assert opinions.opinion_facts(user) == opinions._opinion_facts(user)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_what_a_caller_changes_is_not_kept():
    corpus = search_corpus.build()
    user = corpus.specialist
    facts = opinions.opinion_facts(user)
    count = len(facts)
    facts.clear()
    assert len(opinions.opinion_facts(user)) == count
    matters = opinions.matter_facts(user)
    size = len(matters)
    matters.clear()
    assert len(opinions.matter_facts(user)) == size


@pytest.mark.django_db
def test_a_transaction_that_has_written_reads_the_database():
    # pytest-django's transaction has written the corpus: the cache stands aside.
    corpus = search_corpus.build()
    assert facts_cache.version() is None
    opinions.matter_facts(corpus.specialist)
    assert not facts_cache._entries


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_rolled_back_writes_never_become_anybody_elses_key():
    corpus = search_corpus.build()
    user = corpus.specialist
    before = facts_cache.version()
    from app.matters.models import Matter

    with transaction.atomic():
        Matter.objects.update(title="Tagasi võetud")
        assert facts_cache.version() is None
        transaction.set_rollback(True)
    assert facts_cache.version() == before
    assert "Tagasi võetud" not in {m.title for m in opinions.matter_facts(user).values()}


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_switched_off_it_reads_every_time(settings):
    settings.REPORTING_FACTS_CACHE = False
    corpus = search_corpus.build()
    opinions.matter_facts(corpus.specialist)
    with CaptureQueriesContext(connection) as captured:
        opinions.matter_facts(corpus.specialist)
    assert any('FROM "matters_matter"' in q["sql"] for q in captured.captured_queries)
    assert not any("reporting_factschange" in q["sql"] for q in captured.captured_queries)
    assert not facts_cache._entries


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_reader_is_never_given_another_readers_facts():
    corpus = search_corpus.build()
    people = search_corpus.personas(corpus)
    for user in people.values():
        assert opinions.matter_facts(user) == opinions._matter_facts(user)
    for user in people.values():
        assert opinions.matter_facts(user) == opinions._matter_facts(user)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_reader_under_break_glass_is_never_served_from_the_cache(monkeypatch):
    """A grant is time-bounded and every read it lets through is audited (ADR 0181)."""
    corpus = search_corpus.build()
    user = corpus.specialist
    monkeypatch.setattr(facts_cache, "_under_break_glass", lambda reader: True)
    opinions.matter_facts(user)
    assert not facts_cache._entries
    with CaptureQueriesContext(connection) as captured:
        opinions.matter_facts(user)
    assert any('FROM "matters_matter"' in q["sql"] for q in captured.captured_queries)


@pytest.mark.django_db
def test_the_break_glass_check_asks_the_authorization_rule(monkeypatch):
    from app.core import authorization

    corpus = search_corpus.build()
    monkeypatch.setattr(authorization, "active_break_glass_grant_id", lambda user: "grant")
    assert facts_cache._under_break_glass(corpus.specialist)
    monkeypatch.setattr(authorization, "active_break_glass_grant_id", lambda user: None)
    assert not facts_cache._under_break_glass(corpus.specialist)


def test_requests_run_in_autocommit_under_the_production_settings():
    """The cache stands aside inside an atomic block: a request wrapped in one would never hit."""
    from django.conf import settings

    from config import settings as production

    for alias, database in production.DATABASES.items():
        assert not database.get("ATOMIC_REQUESTS"), alias
    for alias, database in settings.DATABASES.items():
        assert not database.get("ATOMIC_REQUESTS"), alias


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_osakond_reads_the_opinion_facts_once_for_two_requests(client, monkeypatch):
    """A second GET of Osakond is answered from the cache: no GET writes a table the facts read."""
    corpus = search_corpus.build()
    head = search_corpus.personas(corpus)["department_head"]
    client.force_login(head)
    reads = []
    real = opinions._matter_facts

    def counted(user, only=None):
        reads.append(only)
        return real(user, only)

    monkeypatch.setattr(opinions, "_matter_facts", counted)
    first = client.get("/osakond/")
    second = client.get("/osakond/")
    assert first.status_code == second.status_code == 200
    assert reads.count(None) == 1, reads


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_what_is_kept_for_the_application_is_not_handed_to_chatgpt():
    """One reader, two answers: with «Piiratud» and without it (docs/adr/0282)."""
    reader = factories.UserFactory()
    restricted = factories.MatterFactory(visibility=Visibility.RESTRICTED)
    whole = opinions.matter_facts(reader)
    assert restricted.pk in whole
    with without_restricted():
        assert restricted.pk not in opinions.matter_facts(reader)
        assert restricted.pk not in opinions.matter_facts(reader)
    assert opinions.matter_facts(reader) == whole

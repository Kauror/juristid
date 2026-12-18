"""The kept opinion facts serve a narrowed register and «Küsi» too (QA w2-01, w3-04).

Statistika, the sent-opinion counts (Seis, Tegevus), the chart downloads and the
MCP tool pass the reader's register narrowed by a person, a Valdkond or the
filter bar; «Küsi» runs every tool inside an atomic block for its statement
timeout. Both used to read the whole register again on every call. Held here:

* **The same figures.** A narrowed set answered from the kept whole register is
  exactly the answer read from the database for that set — opinions, declined
  requests and deadlines, a credited opinion's label included — for every
  persona, restricted Teemad and TEST Teemad included.
* **Still one reader's facts.** Warming the cache as one reader never changes
  what another is given.
* **The cache is used.** A second Statistika, Seis or Tegevus GET does not read
  the opinion facts again (the «Küsi» call: `test_stats_chat_facts_cache.py`).
"""

from __future__ import annotations

import contextlib
import random
from datetime import date

import pytest
from django.db import connection, transaction

from app.legacy_import.lovable_sync_models import ImportedOpinionCredit
from app.matters.enums import MatterDataClass
from app.reporting import facts_cache, opinion_views, opinions
from tests import factories, search_corpus
from tests.test_imported_opinion_credit import _imported

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture
def no_id_limit(monkeypatch):
    """The test register is small: let every narrowed set count as a large one."""
    monkeypatch.setattr(opinions, "SCOPE_BY_ID_LIMIT", 0)


def _narrowings(user) -> list[dict]:
    """The whole register, each person's Teemad, each Valdkond's, and a random half."""
    whole = opinions.matter_facts(user)
    sets = [dict(whole)]
    for key, _ in opinions.owner_choices(whole.values()):
        sets.append({k: m for k, m in whole.items() if m.owner_key == key})
    for area in {a for m in whole.values() for a, _ in m.areas}:
        sets.append({k: m for k, m in whole.items() if any(a == area for a, _ in m.areas)})
    picked = random.Random(958).sample(  # noqa: S311 - a fixed test sample
        sorted(whole, key=str), len(whole) // 2
    )
    sets.append({k: whole[k] for k in picked})
    return [s for s in sets if s]


def _assert_same_as_database(user) -> None:
    for known in _narrowings(user):
        assert opinions.opinion_facts(user, known) == opinions._opinion_facts(user, known)
        assert opinions.declined_facts(user, known) == opinions._declined_facts(user, known)
        assert opinions.matter_deadlines(user, known) == opinions._matter_deadlines(user, known)


def test_a_narrowed_register_gets_the_databases_answer_for_every_reader(no_id_limit):
    corpus = search_corpus.build()
    people = search_corpus.personas(corpus)
    factories.MatterFactory(title="Testteema vahemälu", data_class=MatterDataClass.TEST)
    for user in people.values():
        _assert_same_as_database(user)
    # Again with every reader's whole register now kept: nobody is given another's.
    assert facts_cache._entries
    for user in reversed(list(people.values())):
        _assert_same_as_database(user)


def test_a_credited_opinion_keeps_the_label_of_the_callers_population(no_id_limit, department_head):
    owner = factories.UserFactory(display_name="Praegune Peeter")
    sender = factories.UserFactory(display_name="Saatja Sirje")
    factories.MatterFactory(owner=sender, reference_year=2025)
    matter = factories.MatterFactory(owner=owner, reference_year=2025)
    factories.MatterFactory(owner=owner, reference_year=2024)
    _imported(matter, date(2025, 3, 10))
    ImportedOpinionCredit.objects.create(
        matter=matter, sent_on=date(2025, 3, 10), owner=sender, basis="test"
    )
    whole = opinions.matter_facts(department_head)
    peeters = {k: m for k, m in whole.items() if m.owner_id == owner.pk}

    narrowed = opinions.opinion_facts(department_head, peeters)

    assert narrowed == opinions._opinion_facts(department_head, peeters)
    (fact,) = narrowed
    assert fact.matter.owner_id == sender.pk
    # The whole register knows Sirje by first name; Peeter's Teemad alone do not.
    assert fact.matter.owner == "Saatja Sirje"
    assert next(f for f in opinions.opinion_facts(department_head)).matter.owner == "Saatja"


def test_a_changed_teema_is_read_from_the_database(no_id_limit, department_head):
    """A caller whose Teema differs from the reader's own is never served the kept answer."""
    from dataclasses import replace

    factories.MatterFactory(owner=department_head)
    whole = opinions.matter_facts(department_head)
    key = next(iter(whole))
    changed = {**whole, key: replace(whole[key], title="Muudetud")}
    assert not opinions._part_of_register(department_head, changed)
    assert opinions._part_of_register(department_head, whole)


def test_below_the_id_limit_a_narrowed_register_is_read_by_id(department_head):
    factories.MatterFactory(owner=department_head)
    whole = opinions.matter_facts(department_head)
    assert len(whole) <= opinions.SCOPE_BY_ID_LIMIT
    assert not opinions._part_of_register(department_head, whole)


def counted_reads(monkeypatch) -> list[bool]:
    reads: list[bool] = []
    for name in ("_opinion_facts", "_declined_facts", "_matter_deadlines"):
        real = getattr(opinions, name, None)
        if real is None:  # the code before QA w2-01 read these only uncached
            continue

        def counted(*args, _real=real, **kwargs):
            reads.append(True)
            return _real(*args, **kwargs)

        monkeypatch.setattr(opinions, name, counted)
    return reads


@pytest.mark.parametrize(
    "path",
    ["/statistika/", "/statistika/?jurist={jurist}", "/statistika/seis/", "/statistika/tegevus/"],
)
def test_a_second_statistika_get_reads_no_opinion_facts(client, monkeypatch, no_id_limit, path):
    corpus = search_corpus.build()
    head = search_corpus.personas(corpus)["department_head"]
    client.force_login(head)
    jurist = opinions.owner_choices(opinions.matter_facts(head).values())[0][0]
    url = path.format(jurist=jurist)
    reads = counted_reads(monkeypatch)
    first = client.get(url)
    built = len(reads)
    second = client.get(url)
    assert first.status_code == second.status_code == 200
    assert built > 0
    assert len(reads) == built, f"{url}: built {built} then {len(reads) - built} more"


def test_the_figures_are_the_same_with_and_without_the_cache(settings, no_id_limit):
    corpus = search_corpus.build()
    for user in search_corpus.personas(corpus).values():
        known = opinions.matter_facts(user)
        params = [{}] + [{"jurist": key} for key, _ in opinions.owner_choices(known.values())]
        for query in params:
            settings.REPORTING_FACTS_CACHE = True
            facts_cache.clear()
            opinion_views.figures_for(user, query)
            kept = opinion_views.figures_for(user, query)
            settings.REPORTING_FACTS_CACHE = False
            assert kept == opinion_views.figures_for(user, query), (user, query)


def test_an_atomic_block_uses_the_cache_only_when_its_caller_says_it_reads():
    corpus = search_corpus.build()
    user = corpus.specialist
    with transaction.atomic():
        opinions.matter_facts(user)
    assert not facts_cache._entries
    # Before QA w3-04 there was no way to say so.
    reading_only = getattr(facts_cache, "reading_only", contextlib.nullcontext)
    with reading_only(), transaction.atomic():
        assert connection.in_atomic_block
        first = opinions.matter_facts(user)
    assert facts_cache._entries
    with reading_only(), transaction.atomic():
        assert opinions.matter_facts(user) == first == opinions._matter_facts(user)


def test_inside_reading_only_a_transaction_that_has_written_reads_the_database():
    corpus = search_corpus.build()
    user = corpus.specialist
    from app.matters.models import Matter

    with facts_cache.reading_only(), transaction.atomic():
        Matter.objects.update(title="Kirjutatud")
        assert facts_cache.version() is None
        assert {m.title for m in opinions.matter_facts(user).values()} == {"Kirjutatud"}
        transaction.set_rollback(True)
    assert not facts_cache._entries

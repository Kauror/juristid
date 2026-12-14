"""A confirmed sender credits an imported opinion (docs/adr/0259, owner 2026-12-14).

An imported «välja saadetud» names nobody, so it is counted for the Teema's owner.
Where the sender was confirmed (`ImportedOpinionCredit`), the one reader of sent
opinions credits that opinion — that Teema, that day, nothing else — to the
confirmed account or former colleague's name, and the Teema's owner stays as it is.
"""

from __future__ import annotations

import datetime as dt
import uuid
from datetime import date

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction

from app.legacy_import.lovable_sync_models import (
    ImportedOpinionCredit,
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.legacy_import.management.commands import credit_imported_opinions as command
from app.matters import my_statistics as ms
from app.reporting import opinions
from app.submissions.enums import SubmissionStatus
from tests import factories

pytestmark = pytest.mark.django_db


def _imported(matter, sent_on: date, source_id: uuid.UUID | None = None) -> LovableOpinionOutcome:
    at = dt.datetime(2026, 12, 1, 3, 0, tzinfo=dt.UTC)
    run = LovableSyncRun.objects.create(
        run_key=f"credit-{uuid.uuid4().hex[:12]}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=at,
        mapping_version="lovable-sync/test",
    )
    return LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=source_id or uuid.uuid4(),
        outcome=OpinionOutcome.SENT,
        sent_on=sent_on,
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=at + dt.timedelta(minutes=LovableOpinionOutcome.objects.count()),
    )


def _fact(user, matter):
    return next(f for f in opinions.opinion_facts(user) if f.matter.matter_id == matter.pk)


@pytest.fixture
def people(department_head):
    owner = factories.UserFactory(display_name="Praegune Peeter")
    sender = factories.UserFactory(display_name="Saatja Sirje")
    # A former colleague the register already knows by name on another Teema.
    factories.MatterFactory(owner=None, former_owner_name="Endine Ene", reference_year=2023)
    return owner, sender


def test_an_imported_opinion_is_the_owners_until_a_sender_is_confirmed(department_head, people):
    owner, _ = people
    matter = factories.MatterFactory(owner=owner, reference_year=2023)
    _imported(matter, date(2023, 3, 10))

    fact = _fact(department_head, matter)
    assert fact.matter.owner_id == owner.pk
    assert fact.actor_id is None
    assert fact.credited_to == ""


def test_a_confirmed_former_colleague_gets_the_opinion_and_no_account_does(department_head, people):
    owner, _ = people
    matter = factories.MatterFactory(owner=owner, reference_year=2023)
    _imported(matter, date(2023, 3, 10))
    ImportedOpinionCredit.objects.create(
        matter=matter, sent_on=date(2023, 3, 10), former_owner_name="Endine Ene", basis="test"
    )

    fact = _fact(department_head, matter)
    assert fact.matter.owner_id is None
    assert fact.matter.owner_key == "n:endine ene"
    assert fact.matter.owner_name == "Endine Ene"
    # The same row as the Teemad Ene owned: one label for one person.
    others = opinions.matter_facts(department_head)
    assert fact.matter.owner in {m.owner for m in others.values() if m.owner_key == "n:endine ene"}
    assert fact.actor_id is None
    data = ms.load_series(owner, date(2026, 12, 14), date(2023, 1, 1), date(2026, 12, 14))
    assert ms.credit_opinion(fact, data.ownership) == "n:endine ene"
    # The Teema itself still belongs to its owner.
    matter.refresh_from_db()
    assert matter.owner_id == owner.pk


def test_a_confirmed_account_is_the_owner_and_the_actor(department_head, people):
    owner, sender = people
    matter = factories.MatterFactory(owner=owner, reference_year=2026)
    _imported(matter, date(2026, 9, 30))
    ImportedOpinionCredit.objects.create(
        matter=matter, sent_on=date(2026, 9, 30), owner=sender, basis="test"
    )

    fact = _fact(department_head, matter)
    assert fact.matter.owner_id == sender.pk
    assert fact.matter.owner_key == f"u:{sender.pk}"
    assert fact.actor_id == sender.pk


def test_a_credit_for_another_day_changes_nothing(department_head, people):
    owner, sender = people
    matter = factories.MatterFactory(owner=owner, reference_year=2026)
    _imported(matter, date(2026, 9, 30))
    ImportedOpinionCredit.objects.create(
        matter=matter, sent_on=date(2026, 9, 29), owner=sender, basis="test"
    )

    assert _fact(department_head, matter).matter.owner_id == owner.pk


def test_a_credit_names_exactly_one_person(people):
    owner, sender = people
    matter = factories.MatterFactory(owner=owner)
    for fields in ({}, {"owner": sender, "former_owner_name": "Endine Ene"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            ImportedOpinionCredit.objects.create(
                matter=matter, sent_on=date(2023, 1, 1), basis="test", **fields
            )


def _one_line(monkeypatch, source_id, reference, day, name):
    monkeypatch.setattr(command, "CONFIRMED", ((str(source_id), reference, day, name),))


def test_the_command_writes_once_and_runs_twice(monkeypatch, people):
    owner, _ = people
    matter = factories.MatterFactory(owner=owner, reference_year=2023, reference_number=39)
    source = uuid.uuid4()
    _imported(matter, date(2023, 3, 10), source)
    _one_line(monkeypatch, source, matter.display_reference, "2023-03-10", "Endine Ene")

    call_command("credit_imported_opinions", "--dry-run")
    assert not ImportedOpinionCredit.objects.exists()
    call_command("credit_imported_opinions")
    call_command("credit_imported_opinions")
    credit = ImportedOpinionCredit.objects.get()
    assert (credit.matter_id, credit.former_owner_name, credit.owner_id) == (
        matter.pk,
        "Endine Ene",
        None,
    )


@pytest.mark.parametrize(
    ("day", "name", "said"),
    [
        ("2023-03-11", "Endine Ene", "saatmise päev"),
        ("2023-03-10", "Keegi Teine", "pole ühegi teema endine vastutaja"),
    ],
)
def test_the_command_refuses_a_line_that_does_not_hold(monkeypatch, people, day, name, said):
    owner, _ = people
    matter = factories.MatterFactory(owner=owner, reference_year=2023, reference_number=39)
    source = uuid.uuid4()
    _imported(matter, date(2023, 3, 10), source)
    _one_line(monkeypatch, source, matter.display_reference, day, name)

    with pytest.raises(CommandError, match=said):
        call_command("credit_imported_opinions")
    assert not ImportedOpinionCredit.objects.exists()


def test_the_list_is_the_fifteen_the_owner_confirmed():
    assert len(command.CONFIRMED) == 15
    assert len({line[0] for line in command.CONFIRMED}) == 15
    names = sorted(line[3] for line in command.CONFIRMED)
    assert names.count("Kaspar") == 7
    assert names.count("Ann") == 3
    assert names.count("Martin") == 3
    assert names.count("Mari-Lii") == 1
    assert names.count("Ireen") == 1


def test_the_letter_of_the_same_act_is_credited_when_it_names_nobody(
    department_head, people, capture_evidence
):
    """Most of the 15 also have the historical Postipoiss letter of the same act, a
    day or two from the register's date; that letter is the one fact counted, and it
    names nobody, so the confirmed sender credits it."""
    owner, sender = people
    matter = factories.MatterFactory(owner=owner, reference_year=2023)
    version = capture_evidence(matter, b"%PDF-1.4 kiri", "kiri.pdf", "application/pdf")
    factories.SubmissionFactory(
        matter=matter,
        title="Kiri",
        status=SubmissionStatus.SENT,
        sent_at=dt.datetime(2023, 7, 5, 9, 0, tzinfo=dt.UTC),
        final_version=version,
        sent_by=None,
        channel="Postipoiss",
    )
    _imported(matter, date(2023, 7, 6))
    ImportedOpinionCredit.objects.create(
        matter=matter, sent_on=date(2023, 7, 6), former_owner_name="Endine Ene", basis="test"
    )

    [fact] = [f for f in opinions.opinion_facts(department_head) if f.matter.matter_id == matter.pk]
    assert fact.source == opinions.SOURCE_SUBMISSION
    assert fact.matter.owner_key == "n:endine ene"

    # A letter a person registered keeps that person.
    other = factories.MatterFactory(owner=owner, reference_year=2023)
    version = capture_evidence(other, b"%PDF-1.4 kiri 2", "kiri2.pdf", "application/pdf")
    factories.SubmissionFactory(
        matter=other,
        title="Kiri",
        status=SubmissionStatus.SENT,
        sent_at=dt.datetime(2023, 7, 5, 9, 0, tzinfo=dt.UTC),
        final_version=version,
        sent_by=sender,
    )
    _imported(other, date(2023, 7, 6))
    ImportedOpinionCredit.objects.create(
        matter=other, sent_on=date(2023, 7, 6), former_owner_name="Endine Ene", basis="test"
    )
    [kept] = [f for f in opinions.opinion_facts(department_head) if f.matter.matter_id == other.pk]
    assert kept.actor_id == sender.pk
    assert kept.matter.owner_id == owner.pk

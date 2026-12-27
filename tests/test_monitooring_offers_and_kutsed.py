"""What Monitooring offers as new, and its line in the bell (owner, 27.12.2026).

A document one Teema's own search came upon and the model called unrelated may still be
a new draft; and an invitation nobody's Teema covers is said as an invitation.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.notifications import feed, inbox
from app.register_watch import candidate_notices, candidates
from app.register_watch.models import (
    CandidateItem,
    CandidateNotice,
    FindingStatus,
    Relevance,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources.items import Item
from tests import factories

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 11, 20)
TITLE = "Näidisseaduse muutmise seaduse eelnõu"


def _found(relevance, status=FindingStatus.PENDING, source=WatchSource.ADR_MKM):
    """One Teema's search came upon the document ``doc:1``."""
    matter = factories.MatterFactory(title="Sünteetiline teema")
    target = WatchTarget.objects.create(
        matter=matter, source=source, identifier=f"otsing {matter.pk}", label="otsing"
    )
    return WatchFinding.objects.create(
        target=target,
        matter=matter,
        external_id="doc:1",
        title=TITLE,
        occurred_on=DAY,
        relevance=relevance,
        status=status,
    )


def _offered(source=WatchSource.ADR_MKM):
    candidates.store(
        source, [Item("doc:1", TITLE, DAY)], since=DAY - dt.timedelta(days=4), marks=set()
    )
    return CandidateItem.objects.filter(external_id="doc:1").exists()


@pytest.mark.parametrize(
    "status", [FindingStatus.PENDING, FindingStatus.DISMISSED, FindingStatus.BASELINE]
)
def test_a_draft_unrelated_to_one_teema_is_offered_as_new(status):
    _found(Relevance.UNRELATED, status)

    assert _offered()


@pytest.mark.parametrize("relevance", ["", Relevance.UNSURE, Relevance.RELEVANT])
def test_a_draft_that_may_be_a_teemas_own_is_not_new(relevance):
    _found(relevance)

    assert not _offered()


@pytest.mark.parametrize("status", [FindingStatus.ADDED, FindingStatus.LINKED])
def test_a_draft_a_person_put_on_a_teema_is_not_new(status):
    _found(Relevance.UNRELATED, status)

    assert not _offered()


def test_one_teema_it_belongs_to_is_enough():
    _found(Relevance.UNRELATED)
    _found(Relevance.RELEVANT)

    assert not _offered()


@pytest.mark.parametrize(
    ("drafts", "agendas", "kutsed", "title", "note", "page"),
    [
        (0, 0, 1, "Riigikogu kutsed", "1 uus kutse", "riigikogu"),
        (0, 0, 2, "Riigikogu kutsed", "2 uut kutset", "riigikogu"),
        (2, 0, 1, "Uued eelnõud", "2 uut eelnõu, 1 uus kutse", "candidates"),
        (0, 1, 1, "Valitsuse info", "valitsuse päevakord, 1 uus kutse", "agendas"),
        (0, 1, 0, "Valitsuse info", "valitsuse päevakord", "agendas"),
        (3, 0, 0, "Uued eelnõud", "3 uut eelnõu", "candidates"),
    ],
)
def test_the_bell_says_what_is_new(drafts, agendas, kutsed, title, note, page, department_head):
    row = CandidateNotice(
        recipient=department_head, candidates=drafts, agendas=agendas, invitations=kutsed
    )
    row.save()

    item = inbox.candidates_item(row)

    assert (item.title, item.note) == (title, note)
    assert item.url == reverse(f"register_watch:{page}")


def test_an_invitation_alone_has_its_line_in_the_bell_and_opens_its_page(client, department_head):
    candidate_notices.notify_invitations(1)

    (item,) = [i for i in inbox.inbox_for(department_head) if i.type == "candidates"]
    assert (item.title, item.note) == ("Riigikogu kutsed", "1 uus kutse")
    CandidateNotice.objects.update(read_at=timezone.now())
    read = feed.lookup(department_head, "candidates", item.pk)
    assert read is not None and (read.title, read.url) == (item.title, item.url)
    client.force_login(department_head)
    assert client.get(item.url).status_code == 200

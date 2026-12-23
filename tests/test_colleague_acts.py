"""«Arvamus registreeritud» and «Teema suletud»: the owner is told what a colleague did.

Owner, 22.12.2026 (`app/notifications/colleague_acts.py`).
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.models import ChangeEvent
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import close_matter
from app.notifications import inbox
from app.notifications.models import PersonalReminder
from app.submissions.enums import SentAtPrecision
from app.submissions.services import (
    register_sent_opinion_on_open_matter,
    void_mistaken_registration,
)
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def register(capture_evidence):
    def _register(matter, actor):
        version = capture_evidence(matter, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
        return register_sent_opinion_on_open_matter(
            document=version.document,
            version=version,
            title="Koja arvamus",
            actor=actor,
            recipients=[factories.OrganisationFactory()],
            sent_at=timezone.now() - dt.timedelta(days=1),
            sent_at_precision=SentAtPrecision.DATE,
        )

    return _register


def _close(matter, actor, **kwargs):
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=actor,
        follow_ups_confirmed=True,
        **kwargs,
    )


def _news(user):
    return [i for i in inbox.inbox_for(user) if i.type == inbox.TYPE_PERSONAL]


def test_an_opinion_somebody_else_registers_tells_the_owner(register, specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist, title="Pakendiseadus")
    register(matter, other_specialist)

    (item,) = _news(specialist)
    assert (item.label, item.title) == ("Arvamus registreeritud", "Pakendiseadus")
    assert item.note == other_specialist.get_short_name()
    assert item.section == inbox.SECTION_INFO and item.kind == inbox.INFO
    assert _news(other_specialist) == []


def test_a_closure_by_somebody_else_tells_the_owner_although_it_is_closed(
    client, specialist, other_specialist
):
    matter = factories.MatterFactory(owner=specialist, title="Suletav teema")
    _close(matter, other_specialist)

    (item,) = _news(specialist)
    assert item.label == "Teema suletud"
    assert inbox.inbox_count(specialist) == len(inbox.inbox_for(specialist))
    client.force_login(specialist)
    body = client.get(reverse("notifications:list")).content.decode()
    assert "Teema suletud" in body and "Suletav teema" in body
    # A colleague's news is not the reader's reminder to change.
    assert "Muuda meeldetuletust" not in body


def test_ones_own_act_and_the_systems_are_silent(register, specialist, other_specialist):
    mine = factories.MatterFactory(owner=specialist)
    register(mine, specialist)
    _close(mine, specialist)
    nobodys = factories.MatterFactory(owner=None)
    _close(nobodys, other_specialist)
    synced = factories.MatterFactory(owner=specialist)
    _close(synced, None)

    assert not PersonalReminder.objects.exists()


def test_deleting_the_opinion_takes_its_notice(register, specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    kept = register(matter, other_specialist)
    mistaken = register(factories.MatterFactory(owner=specialist), other_specialist)

    void_mistaken_registration(submission=mistaken, actor=other_specialist)

    assert [row.source_id for row in PersonalReminder.objects.all()] == [kept.pk]


def test_the_news_stays_with_who_owned_it_and_is_no_review_request(
    register, specialist, other_specialist, department_head
):
    matter = factories.MatterFactory(owner=specialist)
    register(matter, other_specialist)

    assign_matter(matter=matter, owner=other_specialist, actor=department_head)

    assert PersonalReminder.objects.get().recipient == specialist


def test_no_extra_line_in_the_change_log(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    before = ChangeEvent.objects.filter(matter=matter).count()
    _close(matter, other_specialist)
    assert ChangeEvent.objects.filter(matter=matter).count() == before + 1

"""«Vaata üle»: the owners of ticked Teemad are asked to look at them (owner, 17.12.2026).

KO: the head of the lawyers ticks Teemad in the register and presses «Vaata
üle»; each owner gets a notification and the Teema is on their desk
(`app/notifications/review_requests.py`).
"""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts import capabilities
from app.accounts.enums import Capability, UserRole
from app.audit.models import ChangeEvent
from app.matters.closure_services import close_matter
from app.notifications import inbox
from app.notifications.models import PersonalReminder
from tests import factories

pytestmark = pytest.mark.django_db

URL = reverse("matters:bulk_review")


def _requests(matter):
    return PersonalReminder.objects.filter(matter=matter, requested_by__isnull=False)


def test_each_owner_gets_it_in_their_inbox(client, specialist) -> None:
    sandra = factories.UserFactory(display_name="Sandra Saaja")
    marko = factories.UserFactory(display_name="Marko Teine")
    first = factories.MatterFactory(owner=sandra, title="Pakendiseadus")
    second = factories.MatterFactory(owner=marko, title="Töölepingu seadus")
    untouched = factories.MatterFactory(owner=sandra, title="Valimata")
    events = ChangeEvent.objects.count()
    client.force_login(specialist)

    response = client.post(
        URL, {"teemad": [str(first.pk), str(second.pk)], "paring": "staatus=avatud"}, follow=True
    )

    assert response.redirect_chain[-1][0] == f"{reverse('matters:matter_list')}?staatus=avatud"
    assert "Teavitus saadeti 2 teema vastutajatele." in response.content.decode()
    (row,) = _requests(first)
    assert row.recipient == sandra and row.requested_by == specialist
    assert row.remind_on == timezone.localdate()
    assert _requests(second).get().recipient == marko
    assert not _requests(untouched).exists()
    assert ChangeEvent.objects.count() == events, "asking changes nothing about the work"

    (item,) = [i for i in inbox.inbox_for(sandra) if i.type == inbox.TYPE_PERSONAL]
    assert item.label == "Vaata üle" and item.title == "Pakendiseadus"
    assert item.note == f"Saatis {specialist.get_short_name()}"
    assert inbox.inbox_count(sandra) >= 1


def test_skipped_ones_are_said_and_asking_twice_adds_nothing(client, specialist) -> None:
    sandra = factories.UserFactory()
    asked = factories.MatterFactory(owner=sandra)
    nobodys = factories.MatterFactory(owner=None)
    mine = factories.MatterFactory(owner=specialist)
    shut = factories.MatterFactory(owner=sandra)
    close_matter(matter=shut, actor=sandra, disposition="COMPLETED", follow_ups_confirmed=True)
    client.force_login(specialist)
    client.post(URL, {"teemad": [str(asked.pk)]})

    ids = [str(m.pk) for m in (asked, nobodys, mine, shut)]
    body = client.post(URL, {"teemad": ids}, follow=True).content.decode()

    assert _requests(asked).count() == 1
    assert not PersonalReminder.objects.filter(matter__in=[nobodys, mine, shut]).exists()
    assert "Saatmata 1: vastutajal on see teavitus juba ootel." in body
    assert "Saatmata 1: vastutajata." in body
    assert "Saatmata 1: sinu enda teema." in body
    assert "Saatmata 1: suletud." in body


def test_once_read_it_can_be_asked_again(client, specialist) -> None:
    from app.notifications import personal

    sandra = factories.UserFactory()
    matter = factories.MatterFactory(owner=sandra)
    client.force_login(specialist)
    client.post(URL, {"teemad": [str(matter.pk)]})
    personal.mark_read(_requests(matter).get())

    client.post(URL, {"teemad": [str(matter.pk)]})

    assert _requests(matter).count() == 2


@pytest.mark.parametrize("make", [factories.ReaderFactory, factories.AdministratorFactory])
def test_only_those_who_may_assign_work_reach_it(client, make) -> None:
    matter = factories.MatterFactory(owner=factories.UserFactory())
    client.force_login(make())
    assert client.post(URL, {"teemad": [str(matter.pk)]}).status_code in (403, 404)
    assert not PersonalReminder.objects.exists()


def test_a_writer_whose_assign_work_was_withdrawn_cannot_send_it(client) -> None:
    """The case `may_assign_work` exists for: a reader or an administrator is
    already stopped by `business_write_required`, a writer is stopped only here."""
    withdrawn = factories.UserFactory(
        role=UserRole.SPECIALIST,
        capability_overrides={Capability.ASSIGN_WORK.value: capabilities.DENY},
    )
    matter = factories.MatterFactory(owner=factories.UserFactory())
    client.force_login(withdrawn)
    assert client.post(URL, {"teemad": [str(matter.pk)]}).status_code in (403, 404)
    assert not PersonalReminder.objects.exists()


def test_the_bar_offers_it_with_its_explanation(client, specialist, reader) -> None:
    factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    body = client.get(reverse("matters:matter_list")).content.decode()
    assert f'formaction="{URL}" formnovalidate>Saada vastutajale</button>' in body
    assert "Saadab valitud teemade vastutajatele teavituse" in body
    client.force_login(reader)
    page = client.get(reverse("matters:matter_list")).content.decode()
    assert "Saada vastutajale</button>" not in page

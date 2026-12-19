"""«Anna teemad üle»: many Teemad to one colleague at once (owner, 2026-12-14).

Since UI cleanup item 16 (KO 16.12.2026) the Teemad are ticked in the register
and «Anna üle…» posts them from its selection bar; the separate page with ticks
is gone and its address returns to the register. The POST hands the ticked
ones over through `assign_matter`, one Teema at a time, and says what moved,
what already belonged to the recipient and what was refused.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.accounts import capabilities
from app.accounts.enums import Capability, UserRole
from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters import handover_views
from app.matters.models import Matter
from app.matters.source_ownership import SourceOwnedRefusal
from tests import factories

pytestmark = pytest.mark.django_db

URL = reverse("matters:bulk_handover")


def _owner_of(matter: Matter):
    return Matter.objects.values_list("owner_id", flat=True).get(pk=matter.pk)


def test_the_old_page_returns_to_the_register_with_the_same_address(client, specialist) -> None:
    leaving = factories.UserFactory()
    client.force_login(specialist)

    response = client.get(URL, {"vastutaja": str(leaving.pk), "leht": "3"})

    assert response.status_code == 302
    assert response["Location"] == (
        f"{reverse('matters:matter_list')}?vastutaja={leaving.pk}&leht=3"
    )


def test_the_whole_narrowing_moves_when_everything_was_chosen(client, specialist) -> None:
    """«Vali kõik N» sends `koik` and no ids; the narrowing is read again."""
    leaving = factories.UserFactory()
    taker = factories.UserFactory()
    first = factories.MatterFactory(owner=leaving, title="Pakendiseadus")
    second = factories.MatterFactory(owner=leaving, title="Töölepingu seadus")
    elsewhere = factories.MatterFactory(owner=specialist, title="Minu oma")
    client.force_login(specialist)

    response = client.post(
        URL,
        {"owner": str(taker.pk), "koik": "1", "paring": f"vastutaja={leaving.pk}&leht=2"},
        follow=True,
    )

    assert _owner_of(first) == taker.pk
    assert _owner_of(second) == taker.pk
    assert _owner_of(elsewhere) == specialist.pk
    assert response.redirect_chain[-1][0] == (
        f"{reverse('matters:matter_list')}?vastutaja={leaving.pk}&leht=2"
    )
    assert "2 teemat anti üle" in response.content.decode()


def test_the_ticked_teemad_move_and_the_rest_stay(client, specialist) -> None:
    leaving = factories.UserFactory()
    taker = factories.UserFactory(display_name="Ireen Võtja")
    moving = factories.MatterFactory(owner=leaving, title="Pakendiseadus")
    staying = factories.MatterFactory(owner=leaving, title="Töölepingu seadus")
    client.force_login(specialist)

    response = client.post(
        URL,
        {"owner": str(taker.pk), "teemad": [str(moving.pk)], "tagasi": f"vastutaja={leaving.pk}"},
        follow=True,
    )

    assert _owner_of(moving) == taker.pk
    assert _owner_of(staying) == leaving.pk
    assert ChangeEvent.objects.filter(
        event_type=ChangeEventType.MATTER_ASSIGNED, object_id=str(moving.pk)
    ).exists()
    assert (
        response.redirect_chain[-1][0] == f"{reverse('matters:matter_list')}?vastutaja={leaving.pk}"
    )
    assert "1 teema anti üle" in response.content.decode()


def test_a_teema_already_with_the_recipient_is_said_not_moved(client, specialist) -> None:
    taker = factories.UserFactory()
    theirs = factories.MatterFactory(owner=taker)
    client.force_login(specialist)
    response = client.post(URL, {"owner": str(taker.pk), "teemad": [str(theirs.pk)]}, follow=True)
    assert "1 oli juba" in response.content.decode()


def test_a_refused_teema_is_named_and_the_others_still_move(
    client, specialist, monkeypatch
) -> None:
    taker = factories.UserFactory()
    synced = factories.MatterFactory(title="Lovable'i teema")
    ordinary = factories.MatterFactory(title="Eelnõude töölaua teema")
    real_assign = handover_views.assign_matter

    def assign(*, matter, owner, actor):
        if matter.pk == synced.pk:
            raise SourceOwnedRefusal("owner")
        return real_assign(matter=matter, owner=owner, actor=actor)

    monkeypatch.setattr(handover_views, "assign_matter", assign)
    client.force_login(specialist)
    response = client.post(
        URL, {"owner": str(taker.pk), "teemad": [str(synced.pk), str(ordinary.pk)]}, follow=True
    )

    body = response.content.decode()
    assert _owner_of(ordinary) == taker.pk
    assert _owner_of(synced) != taker.pk
    assert "Üle ei antud 1" in body and "vastutajat muudetakse Lovable" in body


def test_ids_that_name_no_visible_teema_move_nothing(client, specialist) -> None:
    """The POST resolves every id through `visible_to` again; nothing else is trusted."""
    taker = factories.UserFactory()
    client.force_login(specialist)
    response = client.post(
        URL,
        {"owner": str(taker.pk), "teemad": ["not-a-uuid", "00000000-0000-0000-0000-000000000000"]},
        follow=True,
    )
    assert "Ühtegi teemat ei olnud valitud." in response.content.decode()


def test_a_recipient_must_be_somebody_work_may_be_given_to(client, specialist) -> None:
    matter = factories.MatterFactory()
    reader = factories.ReaderFactory()
    client.force_login(specialist)
    response = client.post(URL, {"owner": str(reader.pk), "teemad": [str(matter.pk)]}, follow=True)
    assert "Vali, kellele teemad üle anda." in response.content.decode()
    assert _owner_of(matter) != reader.pk


@pytest.mark.parametrize("make", [factories.ReaderFactory, factories.AdministratorFactory])
def test_only_those_who_may_assign_work_reach_it(client, make) -> None:
    matter = factories.MatterFactory()
    taker = factories.UserFactory()
    client.force_login(make())
    assert client.get(URL).status_code in (403, 404)
    response = client.post(URL, {"owner": str(taker.pk), "teemad": [str(matter.pk)]})
    assert response.status_code in (403, 404)
    assert _owner_of(matter) != taker.pk


def test_a_writer_whose_assign_work_was_withdrawn_cannot_hand_over(client) -> None:
    """A reader or an administrator is already stopped by `business_write_required`;
    a writer whose `work.assign` was withdrawn is stopped only by `may_assign_work`."""
    withdrawn = factories.UserFactory(
        role=UserRole.SPECIALIST,
        capability_overrides={Capability.ASSIGN_WORK.value: capabilities.DENY},
    )
    matter = factories.MatterFactory()
    taker = factories.UserFactory()
    client.force_login(withdrawn)
    response = client.post(URL, {"owner": str(taker.pk), "teemad": [str(matter.pk)]})
    assert response.status_code in (403, 404)
    assert _owner_of(matter) != taker.pk


def test_the_register_offers_it_to_those_who_may_assign(client, specialist, reader) -> None:
    factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    body = client.get(reverse("matters:matter_list")).content.decode()
    assert "Anna üle…" in body
    assert 'id="regselect-kellele"' in body
    client.force_login(reader)
    body = client.get(reverse("matters:matter_list")).content.decode()
    assert "Anna üle…" not in body
    assert "Laadi Excel" in body, "a reader still downloads the ticked rows"

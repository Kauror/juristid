"""«Praegu avatud ka: Marko» — who else has this Teema open (docs/adr/0266)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.accounts import shared_gate
from app.audit.models import ChangeEvent, SecurityAuditEvent
from app.matters import presence
from tests import factories
from tests.gate import apply_shared_gate

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _names(specialist, other_specialist):
    for person, name in ((specialist, "Sandra Kask"), (other_specialist, "Marko Tamm")):
        person.display_name = name
        person.save()


def _browser(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _tell(client: Client, matter, **data):
    return client.post(reverse("matters:also_open", kwargs={"pk": matter.pk}), data)


def test_the_other_person_is_named_and_never_oneself(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    one, two = _browser(specialist), _browser(other_specialist)

    assert _tell(one, matter).json() == {"line": ""}
    assert _tell(two, matter).json() == {"line": "Praegu avatud ka: Sandra"}
    assert _tell(one, matter).json() == {"line": "Praegu avatud ka: Marko"}


def test_two_people_are_both_named(specialist, other_specialist, department_head):
    matter = factories.MatterFactory(owner=specialist)
    for person in (other_specialist, department_head):
        _tell(_browser(person), matter)

    names = presence.also_open(matter.pk, specialist)

    assert sorted(names) == sorted(["Marko", department_head.get_short_name()])
    line = _tell(_browser(specialist), matter).json()["line"]
    assert line == f"Praegu avatud ka: {', '.join(names)}"


def test_another_teema_says_nothing(specialist, other_specialist):
    _tell(_browser(other_specialist), factories.MatterFactory(owner=specialist))

    assert _tell(_browser(specialist), factories.MatterFactory(owner=specialist)).json() == {
        "line": ""
    }


def test_leaving_takes_the_name_away_at_once(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    leaving = _browser(other_specialist)
    _tell(leaving, matter)

    assert _tell(leaving, matter, lahkun="1").status_code == 204

    assert presence.also_open(matter.pk, specialist) == []


def test_moving_to_another_page_of_the_teema_is_not_leaving(specialist, other_specialist):
    """The page left and the page opened speak in either order (review, 22.12.2026)."""
    matter = factories.MatterFactory(owner=specialist)
    moving = _browser(other_specialist)
    _tell(moving, matter, leht="esimene")
    _tell(moving, matter, leht="teine")

    _tell(moving, matter, leht="esimene", lahkun="1")

    assert presence.also_open(matter.pk, specialist) == ["Marko"]


def test_closing_one_of_two_tabs_is_not_leaving(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    tabs = _browser(other_specialist)
    _tell(tabs, matter, leht="esimene")
    _tell(tabs, matter, leht="teine")

    _tell(tabs, matter, leht="teine", lahkun="1")
    assert presence.also_open(matter.pk, specialist) == ["Marko"]

    _tell(tabs, matter, leht="esimene", lahkun="1")
    assert presence.also_open(matter.pk, specialist) == []


def test_what_a_browser_calls_its_pages_is_never_stored_unbounded(specialist):
    matter = factories.MatterFactory(owner=specialist)
    for number in range(presence.PAGES + 5):
        presence.note_open(matter.pk, specialist, f"{number:03}" + "x" * 500)

    held = cache.get(presence._key(matter.pk, specialist.pk))

    assert len(held) == presence.PAGES
    assert max(len(name) for name in held) == presence.PAGE_LENGTH


def test_a_page_that_went_silent_is_forgotten(specialist, other_specialist, monkeypatch):
    matter = factories.MatterFactory(owner=specialist)
    monkeypatch.setattr(presence, "PRESENCE_SECONDS", -1)
    _tell(_browser(other_specialist), matter)

    assert presence.also_open(matter.pk, specialist) == []


def test_a_teema_one_may_not_open_answers_404_and_records_nobody(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist, deleted_at=timezone.now())

    assert _tell(_browser(other_specialist), matter).status_code == 404
    assert presence.also_open(matter.pk, specialist) == []


def test_nothing_is_written_to_any_log(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist)
    client = _browser(other_specialist)
    before = (ChangeEvent.objects.count(), SecurityAuditEvent.objects.count())

    _tell(client, matter)
    _tell(client, matter, lahkun="1")

    assert (ChangeEvent.objects.count(), SecurityAuditEvent.objects.count()) == before


def test_one_word_is_a_handful_of_queries(
    specialist, other_specialist, django_assert_max_num_queries
):
    matter = factories.MatterFactory(owner=specialist)
    _tell(_browser(other_specialist), matter)
    client = _browser(specialist)
    _tell(client, matter)

    with django_assert_max_num_queries(14):
        _tell(client, matter)


@pytest.mark.parametrize("route", ["matters:matter_detail", "matters:matter_edit"])
def test_both_pages_carry_the_line_and_it_is_empty(signed_in, specialist, route):
    matter = factories.MatterFactory(owner=specialist)

    body = signed_in.get(reverse(route, kwargs={"pk": matter.pk})).content.decode()

    address = reverse("matters:also_open", kwargs={"pk": matter.pk})
    assert f'<p class="alsoopen" role="status" data-also-open="{address}"></p>' in body


def test_an_open_page_does_not_keep_the_session_alive(settings, specialist):
    """The idle clock is a person's: a Teema left open on a screen still signs out."""
    apply_shared_gate(settings, "seda-parooli-ei-ole-kusagil-mujal")
    matter = factories.MatterFactory(owner=specialist)
    client = _browser(specialist)
    client.post(reverse("accounts:shared_gate"), {"password": "seda-parooli-ei-ole-kusagil-mujal"})
    client.force_login(specialist)
    session = client.session
    earlier = (timezone.now() - timedelta(hours=1)).isoformat()
    session[shared_gate.GATE_LAST_SEEN] = earlier
    session.save()

    _tell(client, matter)
    assert client.session.get(shared_gate.GATE_LAST_SEEN) == earlier

    client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert client.session.get(shared_gate.GATE_LAST_SEEN) != earlier

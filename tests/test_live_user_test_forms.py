"""Live user test 10.12.2026, PR 4: Uus teema and the Teema forms.

L-010 / L-025 / L-093  notes typed for another owner reach them as a Teema note.
L-191                 direction and zero-width controls are stripped from titles.
L-195 / L-265 / L-274 a future arrival and a deadline years away are refused.
L-082 / L-156         the link picker says when it found TEST Teemad.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters.date_order import DEADLINE_TOO_FAR, RECEIVED_IN_FUTURE, deadline_too_far
from app.matters.entry_enums import EntryKind
from app.matters.enums import MatterDataClass
from app.matters.form_fields import clean_date_sanity, clean_title_text
from app.matters.models import Entry, Matter, MatterPersonalNote
from app.search.indexing import rebuild_all
from tests import factories

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")


class _Form:
    def __init__(self) -> None:
        self.errors: dict[str, list[str]] = {}

    def add_error(self, field: str, message: str) -> None:
        self.errors.setdefault(field, []).append(message)


def test_a_note_for_another_owner_is_a_shared_teema_note(client, specialist, other_specialist):
    client.force_login(specialist)

    client.post(
        CREATE,
        {"title": "Märkmega teema", "owner": str(other_specialist.pk), "notes": "Helista Marile"},
    )

    matter = Matter.objects.get(title="Märkmega teema")
    assert matter.owner == other_specialist
    assert Entry.objects.filter(
        matter=matter, kind=EntryKind.NOTE, body__contains="Helista"
    ).exists()
    assert not MatterPersonalNote.objects.filter(matter=matter).exists()


def test_a_note_for_myself_stays_personal(client, specialist):
    client.force_login(specialist)

    client.post(CREATE, {"title": "Minu teema", "notes": "Endale"})

    matter = Matter.objects.get(title="Minu teema")
    assert MatterPersonalNote.objects.filter(matter=matter, author=specialist).exists()


def test_a_title_loses_its_direction_controls(client, specialist):
    assert clean_title_text("‮idiprugat\u200b ") == "idiprugat"
    client.force_login(specialist)

    client.post(CREATE, {"title": "Pealkiri ‮tagurpidi"})

    assert Matter.objects.filter(title="Pealkiri tagurpidi").exists()


def test_future_arrival_and_far_deadline_are_refused():
    today = timezone.localdate()
    form = _Form()

    clean_date_sanity(
        form,
        {
            "received_date": today + dt.timedelta(days=1),
            "response_deadline": dt.date(today.year + 80, 12, 31),
        },
    )

    assert form.errors == {
        "received_date": [RECEIVED_IN_FUTURE],
        "response_deadline": [DEADLINE_TOO_FAR],
    }
    assert not deadline_too_far(today.replace(year=today.year + 4), today)


def test_a_stored_oddity_does_not_block_an_unrelated_edit():
    today = timezone.localdate()
    stored = SimpleNamespace(
        received_date=today + dt.timedelta(days=3), response_deadline=dt.date(2100, 12, 31)
    )
    form = _Form()

    clean_date_sanity(
        form,
        {"received_date": stored.received_date, "response_deadline": stored.response_deadline},
        matter=stored,
    )

    assert form.errors == {}


def test_the_picker_says_it_found_a_test_teema(client, specialist):
    factories.MatterFactory(title="Proovitav pakendiseadus", data_class=MatterDataClass.TEST)
    rebuild_all()
    client.force_login(specialist)

    body = client.get(
        reverse("related_materials:draft_picker"), {"q": "Proovitav pakendiseadus"}
    ).content.decode()

    assert "data-picker-test-hits" in body

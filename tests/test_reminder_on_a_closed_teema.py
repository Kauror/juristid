"""«Lisa meeldetuletus»: a closed Teema takes no reminder that no list would show."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.errors import DomainError
from app.matters.closure_services import close_matter
from app.matters.locks import CLOSED_MATTER_REFUSAL
from app.notifications import personal
from app.notifications.models import PersonalReminder
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def closed(specialist):
    matter = factories.MatterFactory(owner=specialist)
    close_matter(matter=matter, disposition="COMPLETED", actor=specialist)
    matter.refresh_from_db()
    return matter


def test_a_new_reminder_is_refused_with_the_closed_teema_sentence(client, specialist, closed):
    client.force_login(specialist)
    day = timezone.localdate() + timedelta(days=3)
    response = client.post(
        reverse("notifications:personal_create", kwargs={"matter_id": closed.pk}),
        {"remind_on": f"{day:%d.%m.%Y}", "tagasi": "minu_asjad_rida"},
        follow=True,
    )
    html = response.content.decode()
    assert CLOSED_MATTER_REFUSAL in html
    assert "Meeldetuletus lisatud" not in html
    assert not PersonalReminder.objects.exists()


def test_an_old_reminder_keeps_its_note_but_takes_no_new_day(specialist, closed):
    today = timezone.localdate()
    row = PersonalReminder.objects.create(
        recipient=specialist, matter=closed, remind_on=today, read_at=timezone.now()
    )
    with pytest.raises(DomainError, match="Teema on suletud"):
        personal.change(row, remind_on=today + timedelta(days=3), note="", today=today)
    personal.change(row, remind_on=today, note="Parandatud", today=today)
    row.refresh_from_db()
    assert (row.remind_on, row.note, row.read_at is None) == (today, "Parandatud", False)

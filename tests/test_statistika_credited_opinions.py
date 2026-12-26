"""A person's number and the list behind it, where an opinion is credited to somebody else.

An imported opinion may be credited to its confirmed sender (docs/adr/0259) while the
Teema stays with its owner. Both people's figures then have to open lists of the same
length, on Ülevaade and on the tabs with the filter bar.
"""

from __future__ import annotations

import datetime as dt
import uuid
from datetime import date

import pytest
from django.urls import reverse

from app.legacy_import.lovable_sync_models import (
    ImportedOpinionCredit,
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.reporting.context import from_params
from app.reporting.opinion_views import figures_for
from app.reporting.selectors import sent_opinions
from app.taxonomy.models import PolicyArea
from tests import factories

pytestmark = pytest.mark.django_db

YEAR = {"periood": "aasta", "aasta": "2024"}


def _imported(matter, sent_on: date) -> None:
    at = dt.datetime(2026, 12, 1, 3, 0, tzinfo=dt.UTC)
    run = LovableSyncRun.objects.create(
        run_key=f"credited-{uuid.uuid4().hex[:12]}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=at,
        mapping_version="lovable-sync/test",
    )
    LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        outcome=OpinionOutcome.SENT,
        sent_on=sent_on,
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=at,
    )


@pytest.fixture
def people(db):
    """Peeter owns three Teemad; one opinion is Sirje's and one a former colleague's.

    Sirje and the former colleague own no Teema at all.
    """
    owner = factories.UserFactory(display_name="Praegune Peeter")
    sender = factories.UserFactory(display_name="Saatja Sirje")
    area = PolicyArea.objects.order_by("key").first()
    for index, credit in enumerate(
        ({}, {"owner": sender}, {"former_owner_name": "Endine Ene"}), start=1
    ):
        matter = factories.MatterFactory(
            owner=owner, title=f"Teema {index}", reference_year=2024, reference_number=index
        )
        day = date(2024, 3, 10 + index)
        _imported(matter, day)
        if credit:
            ImportedOpinionCredit.objects.create(matter=matter, sent_on=day, basis="test", **credit)
        if credit.get("owner"):
            matter.policy_areas.add(area)
    return owner, sender, area


def _total(client, **params: str) -> int:
    response = client.get(reverse("reporting:opinion_rows"), params)
    assert response.status_code == 200
    return response.context["total"]


def test_every_persons_number_opens_as_many_opinions(client, department_head, people):
    client.force_login(department_head)
    rows = figures_for(department_head, YEAR).summary.owners
    assert sorted(row.count for row in rows) == [1, 1, 1]
    for row in rows:
        assert _total(client, **YEAR, jurist=row.key) == row.count, row.owner
        assert figures_for(department_head, {**YEAR, "jurist": row.key}).summary.sent == row.count


def test_the_picker_offers_somebody_who_only_sent(department_head, people):
    owners = dict(figures_for(department_head, YEAR).owners)
    assert {"n:endine ene", f"u:{people[1].pk}"} <= owners.keys()


def test_a_group_of_a_credited_opinion_opens_that_group(client, department_head, people):
    _, sender, area = people
    client.force_login(department_head)
    # A second opinion of Sirje's, on a Teema with no Valdkond.
    other = factories.MatterFactory(owner=people[0], reference_year=2024, reference_number=9)
    _imported(other, date(2024, 5, 2))
    ImportedOpinionCredit.objects.create(
        matter=other, sent_on=date(2024, 5, 2), basis="test", owner=sender
    )
    found = figures_for(department_head, {**YEAR, "jurist": f"u:{sender.pk}"})
    assert found.summary.sent == 2
    sent = {row.key: row.sent for row in found.areas}
    assert sent[area.key] == 1
    assert _total(client, **YEAR, jurist=f"u:{sender.pk}", valdkond=area.key) == 1


def test_the_owner_filter_counts_what_its_list_shows(client, department_head, people):
    client.force_login(department_head)
    for person in people[:2]:
        context = from_params(department_head, {"periood": "koik", "vastutaja": str(person.pk)})
        assert context.owner_id == person.pk
        assert len(sent_opinions.in_period(context)) == 1
        response = client.get(sent_opinions.rows_url(context))
        assert response.context["total"] == 1
        assert response.context["rows"][0].matter.owner_id == person.pk


def test_the_list_names_every_filter_that_narrowed_it(client, department_head, people):
    _, sender, area = people
    client.force_login(department_head)
    response = client.get(
        reverse("reporting:opinion_rows"),
        {**YEAR, "valdkond": area.key, "vastutaja": str(sender.pk)},
    )
    assert response.context["total"] == 1
    assert response.context["liik"] == f"{area.name_et} · Saatja Sirje"

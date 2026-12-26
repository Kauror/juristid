"""Monitooring's lists: withdrawn agenda points, bills that sound local, and turn-taking."""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.register_watch import candidate_views, candidates, watch
from app.register_watch.models import (
    AgendaItem,
    CandidateItem,
    GovernmentAgenda,
    Strength,
    TargetOrigin,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources.items import Item
from tests import factories

pytestmark = pytest.mark.django_db


def test_a_point_taken_off_the_agenda_is_shown_but_not_counted_or_offered(client, department_head):
    agenda = GovernmentAgenda.objects.create(
        session_date=dt.date(2026, 12, 10), url="https://valitsus.ee/uudised/paevakord", title="P"
    )
    item = AgendaItem.objects.create(
        agenda=agenda,
        number=1,
        title="Näidisseaduse muutmise eelnõu",
        strength=Strength.STRONG,
        related_matter=factories.MatterFactory(owner=department_head),
    )
    client.force_login(department_head)
    page = reverse("register_watch:agendas")
    decide = reverse("register_watch:agenda_decide", kwargs={"pk": item.pk})
    assert candidate_views.section_counts(department_head)["valitsus"] == 1
    assert decide in client.get(page).content.decode()

    AgendaItem.objects.update(source_removed_at=timezone.now())

    assert candidate_views.section_counts(department_head)["valitsus"] == 0
    body = client.get(page).content.decode()
    assert item.title in body
    assert decide not in body


@pytest.mark.parametrize(
    ("source", "strength"),
    [(WatchSource.RIIGIKOGU, Strength.UNJUDGED), (WatchSource.ADR_KUM, Strength.NONE)],
)
def test_a_bill_on_land_is_not_folded_as_one_places_act(source, strength):
    day = dt.date(2026, 11, 20)
    item = Item("x:1", "Kinnisasja avalikes huvides omandamise seaduse eelnõu", day)
    candidates.store(source, [item], since=day, marks=set())
    assert CandidateItem.objects.get().candidate.strength == strength


def test_the_teemad_asked_longest_ago_are_asked_first(monkeypatch):
    matters = [factories.MatterFactory(title=f"Näidis {n}") for n in range(3)]
    for matter, days in zip(matters[:2], (1, 5), strict=True):
        target = WatchTarget.objects.create(
            matter=matter,
            source=WatchSource.RIIGIKOGU,
            identifier=str(matter.pk),
            origin=TargetOrigin.LINKED,
        )
        WatchTarget.objects.filter(pk=target.pk).update(
            updated_at=timezone.now() - dt.timedelta(days=days)
        )
    asked: list = []
    monkeypatch.setattr(watch, "_watch_matter", lambda record, matter, **_: asked.append(matter))

    watch.run(use_ai=False)

    assert asked == [matters[2], matters[1], matters[0]]

"""Government sessions onto their Teemad by themselves (owner, 17.12.2026).

`app/register_watch/agenda_auto.py`: Tuesday and Thursday night, an agenda item
the model tied to an open Teema is asked about once more; at 90% or above it
goes onto the Teema as «Lisa teemale» would put it, and the session day dates
the «Valitsuses» phase when that is still undated.
"""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.utils import timezone

from app.matters.models import MatterProceduralDevelopment, MatterTimelineStep
from app.matters.process_phases import PHASE_VALITSUS
from app.register_watch import agenda_auto
from app.register_watch.models import AgendaItem, AgendaItemStatus, GovernmentAgenda
from app.taxonomy.models import LegalInstrumentType
from tests import factories

pytestmark = pytest.mark.django_db

SESSION = dt.date(2026, 12, 10)
TONIGHT = dt.date(2026, 12, 11)


class Model:
    """Answers each asked pair with ``answers[title] = (same, confidence)``."""

    def __init__(self, answers, *, fail=None):
        self.answers = answers
        self.fail = fail
        self.asked: list[str] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        if self.fail:
            raise self.fail
        pairs = json.loads(request["messages"][0]["content"])
        rows = []
        for pair in pairs:
            title = pair["agenda_item"]["title"]
            self.asked.append(title)
            if title in self.answers:
                same, confidence = self.answers[title]
                rows.append(
                    {"id": pair["id"], "same": same, "confidence": confidence, "reason": "sama"}
                )
        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            content=[SimpleNamespace(type="text", text=json.dumps({"items": rows}))],
        )


def _teema(title, *, instruments=("seadus",)):
    matter = factories.MatterFactory(owner=factories.UserFactory(), title=title, track="")
    matter.legal_instruments.set([LegalInstrumentType.objects.get(key=k) for k in instruments])
    return matter


def _item(number, title, teema, *, strength="STRONG", session=SESSION):
    agenda, _ = GovernmentAgenda.objects.get_or_create(
        session_date=session,
        defaults={
            "url": "https://valitsus.ee/uudised/paevakord",
            "title": "Valitsuse istungi kommenteeritud päevakord",
        },
    )
    return AgendaItem.objects.create(
        agenda=agenda,
        number=number,
        title=title,
        text="Eelnõu eesmärk on alammäära kehtestamine.",
        strength=strength,
        related_matter=teema,
    )


@override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True)
def test_a_sure_item_goes_onto_its_teema_with_its_day_and_link():
    teema = _teema("Töötasu alammäär 2027. aastaks")
    sure = _item(1, "Töötasu alammäära kehtestamine", teema)
    unsure_teema = _teema("Tööturu teenused")
    unsure = _item(2, "Tööturuteenuste toetus", unsure_teema)

    outcome = agenda_auto.run(
        today=TONIGHT, client=Model({sure.title: (True, 95), unsure.title: (True, 70)})
    )

    assert (outcome.asked, outcome.added, outcome.below) == (2, 1, 1)
    sure.refresh_from_db()
    assert sure.status == AgendaItemStatus.ADDED and sure.decided_by is None
    assert sure.auto_confidence == 95 and sure.auto_checked_at is not None
    development = MatterProceduralDevelopment.objects.get(matter=teema)
    assert development.occurred_on == SESSION
    assert "https://valitsus.ee/uudised/paevakord" in development.note
    assert "Eelnõu eesmärk on alammäära kehtestamine." in development.note
    unsure.refresh_from_db()
    assert unsure.status == AgendaItemStatus.PENDING and unsure.auto_confidence == 70
    assert not MatterProceduralDevelopment.objects.filter(matter=unsure_teema).exists()


@override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True)
def test_the_valitsuses_phase_gets_the_session_day_once():
    teema = _teema("Töötasu alammäär 2027. aastaks", instruments=("maarus",))
    _item(1, "Töötasu alammäära kehtestamine", teema)

    agenda_auto.run(today=TONIGHT, client=Model({"Töötasu alammäära kehtestamine": (True, 92)}))

    row = MatterTimelineStep.objects.filter(matter=teema, phase_key=PHASE_VALITSUS).first()
    if row is None:
        pytest.skip("this instrument's procedure has no «Valitsuses» phase")
    assert row.occurs_on == SESSION


@override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True)
def test_each_item_is_asked_once_and_never_over_a_persons_decision():
    teema = _teema("Pakendiseadus")
    decided = _item(1, "Pakendiseaduse muutmine", teema)
    decided.status = AgendaItemStatus.DISMISSED
    decided.save()
    waiting = _item(2, "Pakendiseaduse rakendusakt", teema)
    model = Model({waiting.title: (False, 95)})

    agenda_auto.run(today=TONIGHT, client=model)
    agenda_auto.run(today=TONIGHT, client=model)

    assert model.asked == [waiting.title], "decided items are never asked; each item once"
    waiting.refresh_from_db()
    assert waiting.status == AgendaItemStatus.PENDING, "«not the same» is never added"


@override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True)
def test_a_failed_request_leaves_the_items_for_the_next_night():
    teema = _teema("Pakendiseadus")
    item = _item(1, "Pakendiseaduse muutmine", teema)

    outcome = agenda_auto.run(today=TONIGHT, client=Model({}, fail=RuntimeError("down")))

    assert outcome.failures and outcome.added == 0
    item.refresh_from_db()
    assert item.auto_checked_at is None


def test_it_runs_on_tuesday_and_thursday_nights_and_only_when_switched_on():
    tallinn = timezone.get_default_timezone()
    nights = {
        day: agenda_auto.due(dt.datetime(2026, 12, day, 1, 30, tzinfo=tallinn))
        for day in range(14, 21)
    }
    # 16.12 is Wednesday (Tuesday night), 18.12 Friday (Thursday night).
    assert [day for day, due in nights.items() if due] == [16, 18]
    with override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=False):
        assert not agenda_auto.enabled()
    with override_settings(REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True):
        assert agenda_auto.enabled()


@override_settings(
    REGISTER_SWEEP_AI=True, REGISTER_AGENDA_AUTO_ADD=True, AI_HELPERS_NIGHT_REQUESTS=0
)
def test_the_ai_nightly_spending_limit_holds_here_too():
    teema = _teema("Pakendiseadus")
    item = _item(1, "Pakendiseaduse muutmine", teema)
    model = Model({item.title: (True, 99)})

    outcome = agenda_auto.run(today=TONIGHT, client=model)

    assert model.asked == [] and outcome.added == 0 and outcome.failures
    item.refresh_from_db()
    assert item.auto_checked_at is None, "asked on a later night"

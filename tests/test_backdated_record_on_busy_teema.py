"""A record saved today with an old date: the page says its period holds more."""

from __future__ import annotations

from datetime import date

import pytest

from app.matters.closure_services import change_stage
from app.matters.entry_services import add_entry
from app.matters.episode_timeline import GROUPED_WINDOW, matter_episode_timeline
from app.matters.process_phases import pattern_for
from app.matters.rail_events import acts_by_phase
from app.matters.workspace import add_procedural_development
from app.taxonomy.models import LegalInstrumentType
from app.workflow.models import StageVocabulary
from tests import factories

pytestmark = pytest.mark.django_db


def _busy(specialist, *, backdated: bool):
    """An earlier period that fills the window, then one with little in it."""
    matter = factories.MatterFactory(owner=specialist, stage=None, track="")
    matter.legal_instruments.add(LegalInstrumentType.objects.get(key="seadus"))
    change_stage(
        matter=matter, stage=StageVocabulary.objects.get(key="consultation"), actor=specialist
    )
    for number in range(GROUPED_WINDOW + 5):
        add_entry(matter=matter, author=specialist, body=f"Märge {number:03d}")
    change_stage(
        matter=matter, stage=StageVocabulary.objects.get(key="parliament"), actor=specialist
    )
    if backdated:
        add_procedural_development(
            matter=matter, author=specialist, title="Vana koosolek", occurred_on=date(2020, 3, 2)
        )
    return matter


def _current(matter, user):
    timeline = matter_episode_timeline(matter=matter, user=user)
    return timeline, next(group for group in timeline.groups if group.is_current)


def test_the_period_it_was_saved_in_says_it_holds_more(specialist):
    _timeline, current = _current(_busy(specialist, backdated=True), specialist)

    assert not any(item.procedural_development for item in current.items)
    assert current.partial


def test_a_period_read_whole_stays_unmarked(specialist):
    _timeline, current = _current(_busy(specialist, backdated=False), specialist)

    assert not current.partial


def test_the_rail_count_says_when_it_is_not_everything(specialist):
    matter = _busy(specialist, backdated=False)
    timeline, _current_group = _current(matter, specialist)

    acts = acts_by_phase(timeline, pattern_for(track="", instrument_keys=frozenset({"seadus"})))

    assert any(phase.partial for phase in acts.values())


def test_a_large_import_marks_its_own_period_and_no_other(specialist, monkeypatch):
    """More records than one read takes: an older period with one is still found."""
    monkeypatch.setattr("app.matters.timeline._BACKDATED_READ", 3)
    matter = _busy(specialist, backdated=True)
    for key in ("adopted", "in_force"):
        change_stage(
            matter=matter, stage=StageVocabulary.objects.get(key="consultation"), actor=specialist
        )
        if key == "in_force":
            for number in range(8):
                add_procedural_development(
                    matter=matter,
                    author=specialist,
                    title=f"Vana {number}",
                    occurred_on=date(2020, 3, 2),
                )
        else:
            change_stage(
                matter=matter, stage=StageVocabulary.objects.get(key="parliament"), actor=specialist
            )
    timeline = matter_episode_timeline(matter=matter, user=specialist)

    held = [group.partial for group in timeline.groups if group.episode is not None]
    # Newest first: the import's period, two that hold nothing older, the one
    # with a single old record, and the period the page's rows reach into.
    assert held == [True, False, False, True, True]

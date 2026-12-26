"""An imported OneNote file reads in the `Hetkeseis` period of its own day (docs/adr/0131).

The import stored it in a later period; that period says nothing about the file.
Synthetic data only.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.audit.models import ChangeEvent
from app.matters.entry_services import add_entry
from app.matters.enums import StageEpisodeOrigin
from app.matters.episode_timeline import matter_episode_timeline
from app.matters.models import Entry, MatterStageEpisode
from app.workflow.models import StageVocabulary
from tests import factories
from tests.test_timeline_historical_import import _import, _imports, _utc

pytestmark = pytest.mark.django_db

DAYS = {
    "enne.pdf": _utc(2020, 5, 4, 9),
    "esimene.pdf": _utc(2021, 3, 1, 9),
    "esimene hiljem.pdf": _utc(2021, 4, 1, 9),
    "vahepeal.pdf": _utc(2021, 7, 1, 9),
    "teine.pdf": _utc(2021, 10, 1, 9),
}


def _period(matter, sequence, stage, started, ended=None):
    return MatterStageEpisode.objects.create(
        matter=matter,
        sequence=sequence,
        stage=StageVocabulary.objects.get(key=stage),
        origin=StageEpisodeOrigin.RECORDED,
        started_at=started,
        ended_at=ended,
        is_current=ended is None,
    )


@pytest.fixture
def matter(specialist):
    """Held a stage January to June 2021, none in summer, another since September."""
    matter = factories.MatterFactory(owner=specialist, stage=None, track="")
    _period(matter, 1, "consultation", _utc(2021, 1, 10, 9), _utc(2021, 6, 1, 9))
    _period(matter, 2, "parliament", _utc(2021, 9, 1, 9))
    return matter


def _files(*names):
    return [(name, f"%PDF-1.4 {name}".encode()) for name in names]


def _placed(timeline):
    """Newest group first: its label and its imported files' names, newest first."""
    return [
        (group.label, [row.milestone.what for row in _imports(group.items)])
        for group in timeline.groups
        if _imports(group.items)
    ]


def test_each_file_reads_in_the_period_of_its_own_day(matter, specialist):
    _import(matter, _files(*DAYS, "kuupäevata.pdf"), added=DAYS)
    bound = set(
        ChangeEvent.objects.filter(matter=matter, event_type="EVIDENCE_VERSION_ADDED").values_list(
            "stage_episode__sequence", flat=True
        )
    )
    assert bound == {2}  # the import's own period, on every file

    timeline = matter_episode_timeline(matter=matter, user=specialist)

    first, second = (StageVocabulary.objects.get(key=k) for k in ("consultation", "parliament"))
    assert _placed(timeline) == [
        # A file with no day of its own has only the import's moment.
        (second.label_et, ["kuupäevata.pdf", "teine.pdf"]),
        ("Hetkeseis määramata", ["vahepeal.pdf"]),
        (first.label_et, ["esimene hiljem.pdf", "esimene.pdf"]),
        ("Varasem tegevus", ["enne.pdf"]),
    ]
    assert not any(group.partial for group in timeline.groups)
    for group in timeline.groups:
        moments = [item.occurred_at for item in group.items]
        assert moments == sorted(moments, reverse=True)
    # Each row once, in one group.
    keys = [item.sort_key for group in timeline.groups for item in group.items]
    assert len(keys) == len(set(keys)) == timeline.count


def test_an_unread_file_marks_the_period_of_its_day(matter, specialist, monkeypatch):
    monkeypatch.setattr("app.matters.episode_timeline.GROUPED_WINDOW", 3)
    _import(matter, _files("esimene.pdf"), added=DAYS)
    for number in range(5):
        add_entry(matter=matter, author=specialist, body=f"Märge {number}")

    timeline = matter_episode_timeline(matter=matter, user=specialist)

    assert timeline.has_more and not _placed(timeline)
    assert [g.partial for g in timeline.groups if g.episode is not None] == [True, True]

    # A row read here may have been stored before every period began, so the
    # oldest moment read no longer tells which periods are whole.
    Entry.objects.filter(matter=matter).update(created_at=_utc(2019, 1, 1, 9))
    timeline = matter_episode_timeline(matter=matter, user=specialist)
    first = next(g for g in timeline.groups if g.episode is not None and g.episode.sequence == 1)
    assert first.partial


def test_placing_files_by_their_day_asks_nothing_more(matter, specialist):
    def cost(target):
        with CaptureQueriesContext(
            connection,
        ) as queries:
            matter_episode_timeline(matter=target, user=specialist)
        return len(queries)

    other = factories.MatterFactory(owner=specialist, stage=None, track="")
    _period(other, 1, "consultation", _utc(2021, 1, 10, 9), _utc(2021, 6, 1, 9))
    _period(other, 2, "parliament", _utc(2021, 9, 1, 9))
    _import(matter, _files(*DAYS), added=DAYS)
    _import(other, _files(*DAYS))

    assert cost(matter) == cost(other)

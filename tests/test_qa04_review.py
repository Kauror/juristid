"""QA-04 review closeout: visibility of the commencement-estimate paths (A1),
the transposition fold left as it was (A2), historical date correction on a
closed Teema (B1) and the «Eesolev» rows that are never work (B3).

Synthetic records only. Three viewers throughout:

* the **owner** (participates, so reads the Teema's restricted children);
* a **business reader** (reads restricted content by role, docs/adr/0181);
* a **NORMAL-only colleague** — the narrowed scope `tests/test_department_calendar`
  builds by hand — who must not learn that a restricted child exists, through a
  suppressed estimate, a count, a heading or a changed calendar.

Every assertion names the exact records and days a viewer is shown.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from django.http import QueryDict
from django.utils import timezone

from app.core.enums import Visibility
from app.intelligence.enums import FactStatus
from app.matters import calendar as cal
from app.matters import my_dates
from app.matters.legal_process import KIND_PHASE, RailStep, _fold_into_phase
from app.matters.models import MatterTimelineStep
from app.matters.process_phases import PHASE_JOUSTUMINE
from app.matters.rail_tips import tip_for
from app.workflow.enums import DatePrecision
from tests import factories
from tests.test_department_calendar import narrowed_to_normal
from tests.test_rail_step_date import _file
from tests.test_timeline_added_steps import _rail as rail_steps

pytestmark = pytest.mark.django_db

TODAY = date(2027, 6, 1)
ESTIMATE = date(2027, 9, 15)
RECORDED = date(2027, 1, 1)
YEAR = (date(2027, 1, 1), date(2027, 12, 31))


@pytest.fixture(autouse=True)
def _pinned(monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: TODAY)


@pytest.fixture
def people(db, monkeypatch, specialist, reader):
    narrowed = factories.UserFactory()
    narrowed_to_normal(monkeypatch, narrowed)
    return SimpleNamespace(owner=specialist, reader=reader, narrowed=narrowed)


def _roadmap(matter, *, restricted=False, day=ESTIMATE, precision="EXACT"):
    return MatterTimelineStep.objects.create(
        matter=matter,
        phase_key=PHASE_JOUSTUMINE,
        occurs_on=day,
        occurs_on_precision=precision,
        updated_by=matter.owner,
        visibility_override=Visibility.RESTRICTED if restricted else "",
    )


def _record(matter, *, restricted=False, **extra):
    return factories.EffectiveDateFactory(
        matter=matter,
        date_value=extra.pop("date_value", RECORDED),
        description="§2 jõustub",
        visibility_override=Visibility.RESTRICTED if restricted else "",
        **extra,
    )


# -- what each surface shows ------------------------------------------------


def estimates(user, subject):
    """Calendar estimate events: (matter, day, meaning)."""
    return sorted(
        (e.matter.pk, e.when, e.meaning) for e in cal.estimate_events(user, subject, *YEAR, TODAY)
    )


def commencements(user, subject):
    return sorted(
        (e.matter.pk, e.when) for e in cal.commencement_events(user, subject, *YEAR, TODAY)
    )


def minu(user):
    return sorted(
        (row.matter.pk, row.start, row.meaning) for row in my_dates.estimate_rows(user, TODAY)
    )


def osakond(user):
    """The Osakond calendar as built for the page: every event and its count."""
    query = QueryDict(mutable=True)
    query["kalender"] = "aasta"
    built = cal.build_calendar(user, None, params=query, today=TODAY, query_for=lambda changes: "?")
    commencement = [e for e in built.events if e.category == cal.CATEGORY_COMMENCEMENT]
    return sorted((e.matter.pk, e.when, e.meaning) for e in commencement), built.counts_label


def node(matter, user):
    step = next(s for s in rail_steps(matter, user) if s.key == PHASE_JOUSTUMINE)
    return step.display_date, tuple(tip_for(step).lines)


ROADMAP = cal.ROADMAP_ESTIMATE_MEANING


# ---------------------------------------------------------------------------
# A1 — the six cases
# ---------------------------------------------------------------------------


def test_1_a_restricted_record_never_hides_a_visible_estimate(people):
    matter = _file(people.owner)
    _roadmap(matter)
    _record(matter, restricted=True)

    for who in (people.owner, people.reader):
        assert commencements(who, None) == [(matter.pk, RECORDED)]
        assert estimates(who, None) == []  # the fact wins, for whoever sees it
        assert node(matter, who) == ("1.1.2027", ("1.1.2027 · §2 jõustub", "eeldatav 15.9.2027"))
    assert minu(people.owner) == []

    # The colleague who cannot see the record sees the estimate exactly as if
    # no record existed: same row, same day, same meaning, no trace of 1.1.2027.
    assert commencements(people.narrowed, None) == []
    assert estimates(people.narrowed, None) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert estimates(people.narrowed, people.owner) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert node(matter, people.narrowed) == ("15.9.2027", ("15.9.2027",))
    events, _label = osakond(people.narrowed)
    assert events == [(matter.pk, ESTIMATE, ROADMAP)]


def test_2_a_restricted_estimate_is_absent_for_who_cannot_see_it(people):
    matter = _file(people.owner)
    _roadmap(matter, restricted=True)

    assert estimates(people.owner, people.owner) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert minu(people.owner) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert estimates(people.reader, None) == [(matter.pk, ESTIMATE, ROADMAP)]

    assert estimates(people.narrowed, None) == []
    assert estimates(people.narrowed, people.owner) == []
    assert node(matter, people.narrowed)[0] == ""
    events, label = osakond(people.narrowed)
    assert events == [] and label == "sündmusi ei ole"


def test_3_a_visible_record_and_a_visible_estimate(people):
    matter = _file(people.owner)
    _roadmap(matter)
    _record(matter)

    for who in (people.owner, people.reader, people.narrowed):
        assert commencements(who, None) == [(matter.pk, RECORDED)]
        assert estimates(who, None) == []
        assert node(matter, who) == ("1.1.2027", ("1.1.2027 · §2 jõustub", "eeldatav 15.9.2027"))
    assert minu(people.owner) == []


@pytest.mark.parametrize("how", ["removed", "cancelled"])
def test_4_a_removed_or_cancelled_record_hides_nothing(people, how):
    matter = _file(people.owner)
    _roadmap(matter)
    record = _record(matter)
    if how == "removed":
        record.removed_at = timezone.now()
        record.removed_by = people.owner
        record.save(update_fields=["removed_at", "removed_by"])
    else:
        record.status = FactStatus.CANCELLED
        record.save(update_fields=["status"])

    for who in (people.owner, people.reader, people.narrowed):
        assert commencements(who, None) == []
        assert estimates(who, None) == [(matter.pk, ESTIMATE, ROADMAP)]
        assert node(matter, who)[0] == "15.9.2027"
    assert minu(people.owner) == [(matter.pk, ESTIMATE, ROADMAP)]


def test_5_a_restricted_teema_contributes_nothing_to_who_cannot_see_it(people):
    matter = _file(people.owner)
    matter.visibility = Visibility.RESTRICTED
    matter.save(update_fields=["visibility"])
    _roadmap(matter)
    other = _file(people.owner)
    _roadmap(other)
    _record(other)  # suppresses the other Teema's estimate for everybody

    assert estimates(people.owner, None) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert estimates(people.reader, None) == [(matter.pk, ESTIMATE, ROADMAP)]
    assert estimates(people.narrowed, None) == []
    assert estimates(people.narrowed, people.owner) == []
    events, _label = osakond(people.narrowed)
    assert [(row[0], row[1]) for row in events] == [(other.pk, RECORDED)]


def test_6_different_viewers_see_different_but_exact_populations(people):
    """One world, three viewers, every surface — no count or row depends on
    what a viewer cannot read."""
    a = _file(people.owner)  # estimate + restricted record
    _roadmap(a)
    _record(a, restricted=True)
    b = _file(people.owner)  # restricted estimate only
    _roadmap(b, restricted=True)
    c = _file(people.owner)  # estimate only
    _roadmap(c, day=date(2027, 7, 1), precision="QUARTER")

    expected = {
        people.owner: [(b.pk, ESTIMATE, ROADMAP), (c.pk, date(2027, 7, 1), ROADMAP)],
        people.reader: [(b.pk, ESTIMATE, ROADMAP), (c.pk, date(2027, 7, 1), ROADMAP)],
        people.narrowed: [(a.pk, ESTIMATE, ROADMAP), (c.pk, date(2027, 7, 1), ROADMAP)],
    }
    for who, rows in expected.items():
        assert estimates(who, None) == sorted(rows), who
        events, _label = osakond(who)
        assert [e for e in events if e[2] == ROADMAP] == sorted(rows), who
    assert minu(people.owner) == sorted(expected[people.owner])


# ---------------------------------------------------------------------------
# A2 — transposition untouched; precision is not overlap
# ---------------------------------------------------------------------------


def _phase(key, display, sort_on):
    return RailStep(
        key=key,
        label=key,
        kind=KIND_PHASE,
        state="future",
        display_date=display,
        sort_on=sort_on,
    )


def test_a_transposition_roadmap_date_keeps_dating_its_node():
    """`Ülevõtmise tähtaeg`: the roadmap date still dates the node and the
    recorded deadline is listed beneath it, as before QA-04 — no estimate."""
    from app.matters.legal_process import _MILESTONE_PHASE

    transposition = next(
        (phase, key) for phase, key in _MILESTONE_PHASE.items() if key != PHASE_JOUSTUMINE
    )
    phase, key = transposition
    steps = [_phase(key, "1.6.2027", date(2027, 6, 1))]
    milestone = SimpleNamespace(
        phase=phase, display="1.3.2027", detail="", sort_on=date(2027, 3, 1), record=None
    )
    assert _fold_into_phase(steps, milestone)
    folded = steps[0]
    assert (folded.display_date, folded.sort_on) == ("1.6.2027", date(2027, 6, 1))
    assert folded.notes == ("1.3.2027",)
    assert folded.roadmap_estimate is None
    assert all("eeldatav" not in line for line in tip_for(folded).lines)


@pytest.mark.parametrize(
    ("roadmap", "precision", "record_day", "record_precision", "shown"),
    [
        (date(2027, 7, 1), "QUARTER", date(2027, 8, 1), DatePrecision.EXACT, True),
        (date(2027, 1, 1), "YEAR", date(2027, 1, 1), DatePrecision.EXACT, True),
        (date(2027, 8, 1), "MONTH", date(2027, 8, 1), DatePrecision.MONTH, False),
        (date(2027, 9, 15), "EXACT", date(2027, 9, 15), DatePrecision.EXACT, False),
        (date(2027, 1, 1), "YEAR", date(2027, 1, 1), DatePrecision.YEAR, False),
    ],
    ids=["quarter-vs-day", "year-vs-day", "same-month", "same-day", "same-year"],
)
def test_an_estimate_matches_only_the_same_period_at_the_same_precision(
    people, roadmap, precision, record_day, record_precision, shown
):
    from app.workflow.dates import period_bounds

    matter = _file(people.owner)
    _roadmap(matter, day=roadmap, precision=precision)
    start, end = period_bounds(record_day, record_precision)
    _record(matter, date_value=start, period_end=end, date_precision=record_precision)
    _display, lines = node(matter, people.owner)
    assert any(line.startswith("eeldatav ") for line in lines) is shown, lines


# ---------------------------------------------------------------------------
# B1 — a closed Teema's history is correctable; nothing reopens
# ---------------------------------------------------------------------------


def test_a_closed_teemas_meeting_day_is_corrected_and_nothing_reopens(specialist):
    from app.audit.enums import ChangeEventType
    from app.audit.models import ChangeEvent
    from app.core.dates import start_of_local_day
    from app.matters.closure_services import close_matter
    from app.matters.entry_enums import EntryKind
    from app.matters.entry_services import add_entry, edit_entry, entry_revision_token
    from app.matters.models import Entry, EntryRevision
    from app.matters.stage_episodes import episodes_of
    from app.notifications.models import CommencementReminder, DeadlineNotification
    from app.workflow.enums import Disposition
    from app.workflow.models import NextAction

    matter = factories.MatterFactory(owner=specialist)
    entry = add_entry(
        matter=matter,
        body="<p>Kohtumine</p>",
        author=specialist,
        kind=EntryKind.MEETING,
        occurred_at=start_of_local_day(date(2027, 5, 20)),
    )
    close_matter(matter=matter, disposition=Disposition.OTHER, actor=specialist)
    matter.refresh_from_db()
    closed = (matter.is_open, matter.closed_at, matter.disposition, matter.stage_id)
    episodes = [(e.pk, e.ended_at) for e in episodes_of(matter)]
    actions = NextAction.objects.filter(matter=matter).count()
    notifications = (CommencementReminder.objects.count(), DeadlineNotification.objects.count())
    created, author = entry.created_at, entry.author_id

    edit_entry(
        entry=entry,
        body=entry.body,
        occurred_on=date(2027, 5, 13),
        actor=specialist,
        expected_revision=entry_revision_token(entry),
    )

    entry.refresh_from_db()
    matter.refresh_from_db()
    assert timezone.localtime(entry.occurred_at).date() == date(2027, 5, 13)
    assert (entry.created_at, entry.author_id) == (created, author)
    revision = EntryRevision.objects.get(entry=entry)
    assert revision.occurred_at == start_of_local_day(date(2027, 5, 20))
    assert revision.edited_by_id == specialist.pk
    assert (matter.is_open, matter.closed_at, matter.disposition, matter.stage_id) == closed
    assert [(e.pk, e.ended_at) for e in episodes_of(matter)] == episodes
    assert NextAction.objects.filter(matter=matter).count() == actions
    assert (
        CommencementReminder.objects.count(),
        DeadlineNotification.objects.count(),
    ) == notifications
    assert not ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_REOPENED
    ).exists()
    assert Entry.objects.filter(matter=matter).count() == 1


def test_a_closed_teema_still_refuses_new_activity(signed_in, specialist):
    from django.urls import reverse

    from app.matters.closure_services import close_matter
    from app.matters.entry_enums import EntryKind
    from app.matters.models import Entry
    from app.workflow.enums import Disposition

    matter = factories.MatterFactory(owner=specialist)
    close_matter(matter=matter, disposition=Disposition.OTHER, actor=specialist)
    response = signed_in.post(
        reverse("matters:add_meeting", kwargs={"pk": matter.pk}),
        {"summary": "Uus kohtumine", "occurred_on": "20.05.2027"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code in (400, 403, 404, 409)
    assert not Entry.objects.filter(matter=matter, kind=EntryKind.MEETING).exists()


# ---------------------------------------------------------------------------
# B3 — «Jõustub … Eesolev» is information, never work
# ---------------------------------------------------------------------------


def test_an_upcoming_commencement_row_is_never_the_last_activity_or_work(specialist):
    """The row is drawn from the record on read; it is no activity, no work, never late."""
    from app.matters.activity import activity_of, annotate_last_activity
    from app.matters.models import Matter
    from app.matters.timeline import matter_timeline
    from app.matters.work_items import work_items
    from app.workflow.models import NextAction

    matter = factories.MatterFactory(owner=specialist)

    def last_activity():
        row = annotate_last_activity(Matter.objects.filter(pk=matter.pk), specialist).get()
        return activity_of(row)

    before = last_activity()
    _record(matter, date_value=date(2027, 9, 1))

    items, _more = matter_timeline(matter=matter, user=specialist, limit=50)
    ahead = [i for i in items if getattr(i, "milestone", None) and i.milestone.what == "Jõustub"]
    assert len(ahead) == 1 and ahead[0].milestone.ahead
    assert last_activity() == before
    assert not NextAction.objects.filter(matter=matter).exists()
    mine = [item for item in work_items(specialist, today=TODAY) if item.matter.pk == matter.pk]
    assert not any(item.is_overdue for item in mine)
    assert not any(item.action_kind for item in mine)  # never a Teen / Ootan / Jälgin step

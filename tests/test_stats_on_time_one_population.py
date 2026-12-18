"""«Arvamused tähtajaks» on Tegevus is Ülevaade's «Õigeaegselt» (KO, 2026-12-18; QA w2-07).

Before, Tegevus counted only answered requests naming a sent `Koja arvamus`
and judged them against the deadline in force at sending; Ülevaade, «Küsi» and
the MCP `get_opinion_statistics` count every sent opinion with a deadline. For
2026 that read 65 % on one tab and about 56 % on the next. Both now count the
same opinions by the same rule, so the same year and reader give the same
on-time count, denominator and percent — and the Tegevus list opens exactly
the opinions counted.

The world below holds every kind of sent opinion `opinions.opinion_facts`
reads: a registered opinion (on time and late), a written answer to a request
with no document, an imported statement, one with no deadline, a withdrawn one,
one on a Piiratud Teema, and one on a TEST Teema that no statistic counts.
"""

from __future__ import annotations

import datetime as dt
import uuid
from datetime import date

import pytest

from app.core.enums import Visibility
from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.matters.enums import MatterDataClass
from app.matters.models import MatterResponseDeadline
from app.mcp_server.readers import opinion_statistics
from app.reporting import metric_catalogue as keys
from app.reporting import opinions
from app.reporting.opinion_views import figures_for
from app.reporting.selectors import management
from app.reporting.services import compute
from app.submissions.enums import SubmissionStatus
from tests.test_reporting_management import ANSWERED, _ended, _matter, _sent, at, ctx

pytestmark = pytest.mark.django_db

YEAR = 2025
TODAY = date(2026, 12, 18)


def _imported(matter, sent_on: date, request_deadline: date) -> LovableOpinionOutcome:
    run = LovableSyncRun.objects.create(
        run_key=f"ontime-{uuid.uuid4().hex[:12]}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=dt.datetime(2026, 12, 1, 3, 0, tzinfo=dt.UTC),
        mapping_version="lovable-sync/test",
    )
    return LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        outcome=OpinionOutcome.SENT,
        sent_on=sent_on,
        request_deadline=request_deadline,
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=dt.datetime(2026, 12, 1, 3, 0, tzinfo=dt.UTC),
    )


@pytest.fixture
def world(db, specialist):
    def answered(matter, deadline, sent, *, status=SubmissionStatus.SENT):
        submission = _sent(matter, f"{matter.title} arvamus", at(sent), status=status)
        _ended(
            matter,
            deadline,
            outcome=ANSWERED,
            ended=at(sent, 12),
            requested=at(sent - dt.timedelta(days=20)),
            submission=submission,
        )

    # A registered opinion, on time and late.
    answered(_matter("ajal", owner=specialist), date(YEAR, 3, 6), date(YEAR, 3, 5))
    answered(_matter("hilja", owner=specialist), date(YEAR, 4, 1), date(YEAR, 4, 10))
    # A written answer to a request, with no document: late.
    note = _matter("kirjalik vastus", owner=specialist)
    MatterResponseDeadline.objects.create(
        matter=note,
        deadline=date(YEAR, 5, 1),
        requested_at=at(date(YEAR, 4, 20)),
        outcome=ANSWERED,
        ended_by=specialist,
        answered_on=date(YEAR, 5, 5),
        ended_at=at(date(YEAR, 5, 5)),
    )
    # An imported statement with the request's deadline: on time.
    _imported(_matter("imporditud", owner=specialist), date(YEAR, 6, 1), date(YEAR, 6, 10))
    # No deadline anywhere: counted by neither tab's percentage.
    _sent(_matter("tähtajata", owner=specialist), "Tähtajata arvamus", at(date(YEAR, 7, 1)))
    # Withdrawn since: Ülevaade still counts it (it went out on its day).
    answered(
        _matter("tagasi võetud", owner=specialist),
        date(YEAR, 8, 5),
        date(YEAR, 8, 1),
        status=SubmissionStatus.WITHDRAWN,
    )
    # A Piiratud Teema: every internal reader counts it (docs/adr/0181).
    answered(
        _matter("piiratud", owner=specialist, visibility=Visibility.RESTRICTED),
        date(YEAR, 9, 9),
        date(YEAR, 9, 1),
    )
    # A TEST Teema: no statistic counts it.
    answered(
        _matter("test", owner=specialist, data_class=MatterDataClass.TEST),
        date(YEAR, 10, 1),
        date(YEAR, 10, 20),
    )


@pytest.mark.parametrize("who", ["department_head", "reader", "specialist"])
def test_tegevus_and_ulevaade_give_one_on_time_figure(world, who, request):
    viewer = request.getfixturevalue(who)
    summary = figures_for(viewer, {"periood": "aasta", "aasta": str(YEAR)}).summary
    # Registered on time, imported, Piiratud; late: registered, written answer.
    # The withdrawn one is in neither (KO 2026-12-18), but still a sent opinion.
    assert (summary.on_time, summary.with_deadline) == (3, 5)
    assert summary.sent == 7

    context = ctx(viewer, str(YEAR), today=TODAY)
    result = compute(keys.OPINIONS_ON_TIME, context)
    by = {segment.label: segment.value for segment in result.segments}

    assert by[management.ANSWER_GROUP_LABELS[management.ON_TIME]] == summary.on_time
    assert result.coverage_count == summary.with_deadline
    assert result.value == summary.on_time_share

    mcp = opinion_statistics(viewer, year=YEAR)["figures"]
    assert (mcp["sent_on_time"], mcp["with_deadline"], mcp["on_time_share_percent"]) == (
        result.segments[0].value,
        result.coverage_count,
        result.value,
    )

    # The list behind each number is exactly the opinions counted.
    on_time = management.metric_rows(context, keys.OPINIONS_ON_TIME, management.ON_TIME)
    late = management.metric_rows(context, keys.OPINIONS_ON_TIME, management.LATE)
    every = management.metric_rows(context, keys.OPINIONS_ON_TIME, management.VERIFIABLE)
    assert len(on_time.rows) == summary.on_time
    assert len(late.rows) == summary.with_deadline - summary.on_time
    assert len(every.rows) == summary.with_deadline
    assert "Näidisteema test" not in {row.title for row in every.rows}
    assert "Näidisteema tagasi võetud" not in {row.title for row in every.rows}


def test_an_outsider_counts_nothing_on_either_tab(world, administrator):
    summary = figures_for(administrator, {"periood": "aasta", "aasta": str(YEAR)}).summary
    result = compute(keys.OPINIONS_ON_TIME, ctx(administrator, str(YEAR), today=TODAY))
    assert summary.with_deadline == result.coverage_count == 0


def test_a_withdrawn_opinion_is_no_answer_on_time_but_stays_sent(world, department_head):
    """KO 2026-12-18: out of «Õigeaegselt» on both tabs, still in the sent count."""
    facts = {f.matter.title: f for f in opinions.opinion_facts(department_head)}
    withdrawn = facts["Näidisteema tagasi võetud"]
    assert withdrawn.withdrawn and withdrawn.deadline == date(YEAR, 8, 5)
    assert withdrawn.on_time is None
    sent = figures_for(department_head, {"periood": "aasta", "aasta": str(YEAR)}).summary.sent
    assert sent == 7


def test_a_letter_named_by_two_requests_answers_the_last_ended_one(db, department_head):
    """The pick is the one-deadline rule's «last ended», not the order rows come back in."""
    matter = _matter("kaks küsimist", reporting_year=YEAR)
    letter = _sent(matter, "Kahele vastav arvamus", at(date(YEAR, 3, 10)))
    # Written first, ended last: an unordered read returns it first.
    _ended(
        matter,
        date(YEAR, 3, 9),
        outcome=ANSWERED,
        ended=at(date(YEAR, 3, 12)),
        requested=at(date(YEAR, 3, 1)),
        submission=letter,
    )
    _ended(
        matter,
        date(YEAR, 3, 20),
        outcome=ANSWERED,
        ended=at(date(YEAR, 3, 11)),
        requested=at(date(YEAR, 2, 20)),
        submission=letter,
    )
    (fact,) = [
        f for f in opinions.opinion_facts(department_head) if f.matter.matter_id == matter.pk
    ]
    assert fact.deadline == date(YEAR, 3, 9)
    assert fact.on_time is False
    rows = management.answer_rows(ctx(department_head, str(YEAR), today=TODAY))
    assert [(row.deadline, row.group) for row in rows] == [(date(YEAR, 3, 9), management.LATE)]

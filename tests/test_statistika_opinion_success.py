"""Statistika's «Koja arvamuste arvestamine» (docs/adr/0264; owner, 25.12.2026).

The opinions sent and the Teemad they were sent on, each with how many were taken into account.
One accepted proposal, wholly or partly, makes its opinion a success, and one such opinion its
Teema. What a lawyer has not answered yet is «Tulemus teadmata», never a failure. Opinions sent
in 2026 or later only, for the department only, while the helper is on for all of it.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import pytest
from django.urls import reverse

from app.ai_helpers import ledger
from app.ai_helpers.enums import ListingState, ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal, OpinionListing
from app.reporting import opinion_views, proposal_outcomes
from app.submissions.models import Submission
from tests import factories
from tests.test_statistika_proposal_outcomes import SENT, YEAR_2026, _on, _opinion, _page

pytestmark = pytest.mark.django_db

TITLE = "Koja arvamuste arvestamine"
YES, PARTLY, NO, OPEN = Verdict.YES, Verdict.PARTLY, Verdict.NO, ""


def _read(*marks: str, sent: dt.datetime = SENT, on: Any = None) -> Submission:
    """A sent opinion the helper has read, with one proposal per mark ("" is not answered)."""
    if on is None:
        submission = _opinion(sent)
    else:
        submission = factories.send_opinion_through_services(on, factories.UserFactory())
        Submission.objects.filter(pk=submission.pk).update(sent_at=sent)
        submission.refresh_from_db()
    OpinionListing.objects.create(submission=submission, state=ListingState.DONE)
    for place, mark in enumerate(marks, 1):
        KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=f"Ettepanek {place}",
            quote="Teeme ettepaneku",
            verdict=mark,
        )
    return submission


def _success(user: Any, **params: str) -> proposal_outcomes.Success | None:
    found = opinion_views.figures_for(user, params or YEAR_2026)
    return proposal_outcomes.success(user, found.facts, found.period)


def _counts(tally: proposal_outcomes.Tally) -> tuple[int, ...]:
    """Total, then Arvestati, Ei arvestatud, Tulemus teadmata, Ettepanekuta."""
    return (tally.total, *(part.count for part in tally.parts))


def test_ten_opinions_on_one_teema_and_one_success(specialist):
    """The owner's own example: 1 of 10 by opinions, 1 of 1 by Teemad."""
    _on()
    first = _read(NO, YES, NO)
    for _ in range(9):
        _read(NO, on=first.matter)
    found = _success(specialist)
    assert found is not None
    assert _counts(found.opinions) == (10, 1, 9, 0, 0)
    assert _counts(found.matters) == (1, 1, 0, 0, 0)


@pytest.mark.parametrize(
    ("marks", "part"),
    [
        ((YES,), "arvestati"),
        ((PARTLY,), "arvestati"),
        ((NO, OPEN, PARTLY), "arvestati"),
        ((NO, NO), "ei"),
        ((NO, OPEN), "teadmata"),
        ((OPEN,), "teadmata"),
        ((), "ettepanekuta"),
    ],
)
def test_an_opinions_result_comes_from_the_lawyers_answers(specialist, marks, part):
    _on()
    _read(*marks)
    found = _success(specialist)
    assert found is not None
    for tally in found.tallies:
        assert {p.key: p.count for p in tally.parts if p.count} == {part: 1}
    assert found.opinions.taken == (1 if part == "arvestati" else 0)


def test_a_teema_with_an_open_opinion_is_not_a_failure(specialist):
    _on()
    failed = _read(NO)
    _read(OPEN, on=failed.matter)
    none = _read()
    _read(NO, on=none.matter)
    found = _success(specialist)
    assert found is not None
    assert _counts(found.opinions) == (4, 0, 2, 1, 1)
    assert _counts(found.matters) == (2, 0, 1, 1, 0)


def test_an_opinion_nobody_has_read_is_unknown_not_without_proposals(specialist):
    _on()
    _opinion()
    failed = _opinion()
    OpinionListing.objects.create(submission=failed, state=ListingState.FAILED)
    found = _success(specialist)
    assert found is not None
    assert _counts(found.opinions) == (2, 0, 0, 2, 0)


def test_a_merged_proposal_takes_the_mark_it_was_merged_into(specialist):
    _on()
    first = _read(OPEN)
    second = _read(OPEN, on=first.matter)
    actor = factories.UserFactory()
    kept = ledger.merge(list(KodaProposal.objects.all()), actor=actor)
    ledger.mark(kept, actor=actor, verdict=YES, note="")
    assert KodaProposal.objects.get(submission=second).status == ProposalStatus.DISMISSED
    found = _success(specialist)
    assert found is not None
    assert _counts(found.opinions) == (2, 2, 0, 0, 0)


def test_only_opinions_sent_in_2016_or_later_count(specialist):
    _on()
    _read(YES, sent=dt.datetime(2015, 12, 31, 21, 59, tzinfo=dt.UTC))  # 23:59 in Tallinn
    long_period = {"periood": "vali", "alates": "2014-01-01", "kuni": "2026-12-19"}
    assert _success(specialist, **long_period) is None
    _read(NO, sent=dt.datetime(2015, 12, 31, 22, 0, tzinfo=dt.UTC))
    found = _success(specialist, **long_period)
    assert found is not None
    assert _counts(found.opinions) == (1, 0, 1, 0, 0)


def test_the_total_is_the_pages_own_count_of_sent_opinions(client, specialist):
    _on()
    _read(YES)
    _opinion()
    figures = opinion_views.figures_for(specialist, YEAR_2026)
    found = _success(specialist)
    assert found is not None
    assert found.opinions.total == figures.summary.sent == 2


def test_nothing_mocked_counts_in_production(specialist, settings):
    _on()
    _read(YES)
    KodaProposal.objects.update(mocked=True)
    OpinionListing.objects.update(mocked=True)
    settings.APPLICATION_ENVIRONMENT = "production"
    found = _success(specialist)
    assert found is not None
    assert _counts(found.opinions) == (1, 0, 0, 1, 0)


def test_drawn_for_the_department_only(client, specialist):
    submission = _read(YES)
    assert TITLE not in _page(client, specialist)  # the helper is off
    _on(matters=[submission.matter])
    assert TITLE not in _page(client, specialist)  # on for listed Teemad only
    _on()
    assert TITLE in _page(client, specialist)
    owner = submission.matter.owner or factories.UserFactory()
    assert TITLE not in _page(client, specialist, jurist=f"u:{owner.pk}")


def test_the_page_shows_the_approved_words_and_no_others(client, specialist):
    _on()
    _read(YES)
    page = _page(client, specialist)
    block = page[page.index('aria-labelledby="stat-arvestamine"') :].partition("</section>")[0]
    words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", "<" + block)).strip()
    rows = "Arvestati 1 Ei arvestatud 0 Tulemus teadmata 0 Ettepanekuta 0"
    assert words == (
        f"{TITLE} Lisa enda statistika lauale: {TITLE} Lisa enda statistika lauale "  # ADR 0281
        f"Saadetud arvamused 1 neist arvestati 1 {rows} "
        f"Teemad, mille kohta arvamus saadeti 1 neist arvestati 1 {rows}"
    )
    assert client.get(reverse("reporting:dashboard")).status_code == 200


def test_a_mark_has_the_same_colour_in_both_blocks(specialist):
    _on()
    _read(YES, PARTLY, NO)
    found = opinion_views.figures_for(specialist, YEAR_2026)
    marks = proposal_outcomes.block(specialist, found.period, lambda **_: "")
    success = _success(specialist)
    assert marks is not None and success is not None
    parts = {part.key: part.slot for part in success.opinions.parts}
    slots = {line.key: line.slot for line in marks.confirmed.lines}
    assert slots[YES] == parts["arvestati"] == "yes"
    assert slots[NO] == parts["ei"] == "no"
    assert len(set(slots.values())) == 3

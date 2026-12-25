"""Sessions outside Wednesday–Friday, and weeks with two of them (25.12.2026).

24.12.2026 fell on a Thursday, so that week had no session and the next one was on
Tuesday 29.12.2026 — a day the reader did not look at. A session is now looked for on
every working day, and an extra session stored early in the week never hides the
ordinary Thursday one.

No test contacts valitsus.ee or the model: every page is the trimmed 19.11.26 copy in
tests/fixtures/valitsus/ with its date changed, and every address answers from a table.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core import nightly_outcome as no
from app.register_watch import agenda
from app.register_watch.models import AgendaCheckState, GovernmentAgenda
from app.register_watch.sources import valitsus
from tests.test_government_agenda_publication import (
    PAGE,
    SITEMAP_PAGE,
    Site,
    _classified,
    listing,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("department_head")]

#: The week of 28.12.2026: the year's last ordinary session is on Tuesday.
MONDAY = dt.date(2026, 12, 28)
TUESDAY, WEDNESDAY, THURSDAY, FRIDAY = (MONDAY + dt.timedelta(days=n) for n in range(1, 5))


def address(day: dt.date) -> str:
    return valitsus.candidate_paths(day)[0]


def page(day: dt.date) -> str:
    short = f"{day.day}.{day.month}.{day.year % 100}"
    spaced = f"{day.day}. {day.month}. {day.year % 100}"
    return PAGE.replace("19.11.26", short).replace("19. 11. 26", spaced)


@pytest.fixture
def site(monkeypatch):
    table = Site()
    monkeypatch.setattr(valitsus, "get_text", table)
    return table


def _publish(site: Site, *days: dt.date) -> None:
    site.answers.update({address(day): page(day) for day in days})
    site.answers[SITEMAP_PAGE] = listing(*(address(day) for day in days))


def _run(today: dt.date):
    return agenda.run(today=today, use_ai=False)


def _sessions(outcome) -> list[dt.date]:
    return [one.session_date for one in outcome.stored]


def test_a_tuesday_session_is_found_the_night_before_it(site):
    # Published on Monday afternoon: the cycle going into Tuesday reads it.
    assert _run(MONDAY).stored == []
    _publish(site, TUESDAY)
    outcome = _run(TUESDAY)
    assert _sessions(outcome) == [TUESDAY] and outcome.errors == []
    assert outcome.checks[0].state == AgendaCheckState.STORED
    assert outcome.checks[0].session_date == TUESDAY


def test_a_week_with_only_a_tuesday_session_is_never_missing(site):
    _publish(site, TUESDAY)
    _run(TUESDAY)
    for night in (WEDNESDAY, THURSDAY, FRIDAY):
        outcome = _run(night)
        assert outcome.stored == [] and outcome.errors == [] and not outcome.missing
        assert outcome.checks[0].state == AgendaCheckState.ALREADY_STORED
        assert _classified(outcome).outcome == no.SUCCEEDED_NO_NEW
    after = dt.datetime.combine(FRIDAY, dt.time(6), tzinfo=agenda.TALLINN)
    assert agenda.missing_this_week(after) is False


def test_a_monday_session_is_read_in_the_cycle_of_its_own_day(site):
    _publish(site, MONDAY)
    assert _sessions(_run(MONDAY)) == [MONDAY]


def test_an_ordinary_thursday_ends_the_weeks_search(site):
    _publish(site, THURSDAY)
    assert _sessions(_run(THURSDAY)) == [THURSDAY]
    site.asked.clear()
    outcome = _run(FRIDAY)
    # Only the stored page is read again, for revisions: no listing, no guess.
    assert site.asked == [address(THURSDAY)]
    assert outcome.checks[0].discovery_ok is None


def test_an_extra_early_session_does_not_hide_the_thursday_one(site):
    _publish(site, TUESDAY)
    assert _sessions(_run(TUESDAY)) == [TUESDAY]

    waiting = _run(WEDNESDAY)
    assert waiting.stored == [] and waiting.checks[0].state == AgendaCheckState.ALREADY_STORED
    assert waiting.checks[0].discovery_ok is True

    _publish(site, TUESDAY, THURSDAY)
    outcome = _run(THURSDAY)
    assert _sessions(outcome) == [THURSDAY] and outcome.errors == []
    (check,) = outcome.checks
    assert (check.state, check.session_date) == (AgendaCheckState.STORED, THURSDAY)
    assert GovernmentAgenda.objects.count() == 2
    # The next night stores neither of them again.
    assert _run(FRIDAY).stored == [] and GovernmentAgenda.objects.count() == 2


def test_two_sessions_published_together_are_both_stored_in_one_night(site):
    _publish(site, TUESDAY, THURSDAY)
    outcome = _run(THURSDAY)
    assert _sessions(outcome) == [TUESDAY, THURSDAY] and outcome.errors == []
    assert outcome.checks[0].session_date == THURSDAY


def test_no_address_is_guessed_once_an_early_session_is_stored(site):
    _publish(site, TUESDAY)
    _run(TUESDAY)
    site.asked.clear()
    _run(THURSDAY)
    guesses = {
        path for day in (WEDNESDAY, THURSDAY, FRIDAY) for path in valitsus.candidate_paths(day)
    }
    assert not guesses & set(site.asked)


@pytest.mark.parametrize("answer", [403, 503])
def test_a_listed_second_session_that_cannot_be_read_is_said(site, answer):
    _publish(site, TUESDAY, THURSDAY)
    site.answers[address(THURSDAY)] = answer
    first = _run(THURSDAY)  # both looked for in one run
    assert _sessions(first) == [TUESDAY] and first.errors
    assert first.checks[0].source_failures == len(first.errors)
    second = _run(FRIDAY)  # the early one already stored
    assert second.stored == [] and second.errors
    assert _classified(second).outcome == no.PARTIAL


def test_both_sessions_are_read_again_for_revisions(site):
    _publish(site, TUESDAY, THURSDAY)
    _run(THURSDAY)
    site.asked.clear()
    _run(FRIDAY)
    assert set(site.asked) == {address(TUESDAY), address(THURSDAY)}


def test_an_empty_week_is_still_missing_only_after_fridays_cycle(site):
    assert not _run(THURSDAY).missing
    assert _run(FRIDAY).missing

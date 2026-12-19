"""`get_opinion_statistics`: Statistika «Arvamused» for a period (docs/adr/0243 §6).

The arithmetic is settled by `test_opinion_stats` and `test_statistika_dashboard`. Held here: the
tool returns the page's own figures (the same function), takes the period as the page does,
refuses a period or a lawyer it cannot read instead of guessing, counts only what the reader may
see, never counts TEST data, and is not a ranking.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from django.utils import timezone

from app.legacy_import.lovable_sync_models import OpinionOutcome
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.reporting import opinion_stats as stats
from app.reporting.opinion_views import figures_for
from app.taxonomy.models import PolicyArea
from tests import factories
from tests.test_statistika_dashboard import (  # noqa: F401
    INSIDE,
    OUTSIDE,
    TODAY,
    _imported,
    frozen_today,
)

pytestmark = pytest.mark.django_db


def _sent(owner, day=INSIDE, **kwargs):
    matter = factories.MatterFactory(owner=owner, **kwargs)
    _imported(matter, OpinionOutcome.SENT, day)
    return matter


def test_the_figures_are_the_pages_own(specialist, department_head):
    _sent(department_head)
    _sent(specialist)
    _sent(specialist, OUTSIDE)

    answer = readers.opinion_statistics(specialist)
    page = figures_for(specialist, {})

    assert answer["figures"]["opinions_sent"] == page.summary.sent == 2
    assert answer["figures"]["opinions_sent_before"] == page.summary.sent_before
    assert answer["period"]["from"] == page.period.start.isoformat()
    assert sum(row["sent"] for row in answer["by_lawyer"]) == 2
    assert sum(row["sent"] for row in answer["by_month"]) == 2


def test_the_default_period_is_the_last_twelve_months(specialist):
    answer = readers.opinion_statistics(specialist)

    assert answer["period"]["to"] == TODAY.isoformat()
    assert answer["period"]["from"] == stats.rolling_period("12", TODAY).start.isoformat()


def test_a_calendar_year_and_a_custom_range_are_read_as_the_page_reads_them(
    specialist, department_head
):
    _sent(department_head, dt.date(2025, 3, 3))
    _sent(department_head, dt.date(2026, 2, 2))

    by_year = readers.opinion_statistics(specialist, year=2025)
    custom = readers.opinion_statistics(specialist, start="2026-01-01", end="2026-03-31")

    assert by_year["figures"]["opinions_sent"] == 1
    assert by_year["period"]["from"] == "2025-01-01"
    assert custom["figures"]["opinions_sent"] == 1
    assert custom["period"]["to"] == "2026-03-31"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"year": 2010},
        {"year": 2099},
        {"start": "2026-03-01"},
        {"start": "2026-05-01", "end": "2026-04-01"},
        {"start": "2026-01-01", "end": "2999-01-01"},
        {"period": "9m"},
    ],
)
def test_a_period_the_page_cannot_read_is_refused_not_turned_into_the_default(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.opinion_statistics(specialist, **kwargs)


def test_one_lawyer_by_name_and_an_unknown_name_is_refused(specialist, department_head):
    _sent(department_head)
    _sent(specialist)
    names = [row["lawyer"] for row in readers.opinion_statistics(specialist)["by_lawyer"]]
    one = names[0]

    narrowed = readers.opinion_statistics(specialist, lawyer=one)
    assert narrowed["figures"]["opinions_sent"] == 1
    assert narrowed["lawyer"] == one

    with pytest.raises(InvalidArgument):
        readers.opinion_statistics(specialist, lawyer="Olematu Inimene")


def test_a_test_matter_is_never_counted(specialist):
    from app.matters.enums import MatterDataClass

    _sent(specialist)
    _sent(specialist, data_class=MatterDataClass.TEST)

    assert readers.opinion_statistics(specialist)["figures"]["opinions_sent"] == 1


def test_it_says_what_it_is_and_is_not(specialist):
    answer = readers.opinion_statistics(specialist)
    note = answer["note"]

    assert "not recomputed" in note
    assert "not a ranking" in note
    assert "Minu statistika" in note
    assert set(answer) >= {"period", "figures", "by_lawyer", "by_month", "trends", "records"}


def test_the_answer_serialises(specialist, department_head):
    _sent(department_head)

    json.dumps(readers.opinion_statistics(specialist))


def test_an_administrator_without_a_business_role_reads_nothing(administrator):
    with pytest.raises(NotFound):
        readers.opinion_statistics(administrator)


def test_the_tool_changes_nothing(specialist, department_head):
    from app.matters.models import Matter

    _sent(department_head)
    before = Matter.objects.count()

    readers.opinion_statistics(specialist)

    assert Matter.objects.count() == before
    assert timezone.localdate() == TODAY


def test_every_business_reader_gets_the_pages_figures_and_a_stranger_gets_nothing(
    specialist, reader, department_head, administrator
):
    """The page shows every authorized internal user the same figures (docs/adr/0181, 0214): the
    per-lawyer counts are the same for a head, a specialist, a read-only colleague and a
    break-glass operator, equal to the page's own; an anonymous caller gets NotFound."""
    from tests.break_glass import grant_to

    _sent(specialist)
    _sent(department_head)
    operator = grant_to(administrator)
    expected = [(row.owner, row.count) for row in figures_for(specialist, {}).summary.owners]
    assert expected

    for user in (department_head, specialist, reader, operator):
        answer = readers.opinion_statistics(user)
        assert [(row["lawyer"], row["sent"]) for row in answer["by_lawyer"]] == expected

    with pytest.raises(NotFound):
        readers.opinion_statistics(None)


def test_one_valdkond_narrows_every_figure_and_lists_its_opinions(
    specialist, department_head, settings
):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    labour = PolicyArea.objects.get(key="valistoojoud")
    other = PolicyArea.objects.get(name_et="Keskkond")
    first = _sent(department_head, dt.date(2026, 2, 2), title="Välismaalaste seaduse muutmine")
    second = _sent(specialist, dt.date(2026, 3, 3), title="Töölubade eelnõu")
    third = _sent(specialist, dt.date(2026, 3, 4))
    first.policy_areas.add(labour)
    second.policy_areas.add(labour, other)
    third.policy_areas.add(other)

    answer = readers.opinion_statistics(
        specialist, year=2026, valdkond="välistööjõud", with_opinions=True
    )

    assert answer["valdkond"] == "Välistööjõud"
    assert answer["figures"]["opinions_sent"] == 2
    assert sum(row["sent"] for row in answer["by_month"]) == 2
    assert [row["title"] for row in answer["opinions"]] == [
        "Töölubade eelnõu",
        "Välismaalaste seaduse muutmine",
    ]
    assert answer["opinions"][0]["month"] == "2026-03"
    assert (
        answer["opinions"][0]["valdkonnad"] == "Keskkond, Välistööjõud"
        or answer["opinions"][0]["valdkonnad"] == "Välistööjõud, Keskkond"
    )
    assert answer["opinions_total"] == 2 and answer["opinions_has_more"] is False
    assert json.loads(json.dumps(answer)) == answer
    # Without the switch, no list; an unknown Valdkond names the ones there are.
    assert "opinions" not in readers.opinion_statistics(specialist, year=2026)
    with pytest.raises(InvalidArgument, match="Keskkond"):
        readers.opinion_statistics(specialist, valdkond="Kosmos")


def test_the_listed_addressee_is_never_an_organisation_only_copied_in(specialist, settings):
    """An opinion's `addressee` is where it was sent: a «Teadmiseks» recipient is not
    listed (ENG-061 class, code QA w3-01)."""
    from app.submissions.models import Submission, SubmissionRecipient
    from app.submissions.services import set_recipients

    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    matter = factories.MatterFactory(owner=specialist, title="Teema A")
    submission = factories.send_opinion_through_services(matter, specialist)
    Submission.objects.filter(pk=submission.pk).update(
        sent_at=timezone.make_aware(dt.datetime(2026, 6, 1, 10, 0))
    )
    SubmissionRecipient.objects.filter(submission=submission).delete()
    addressee = factories.OrganisationFactory(name="Rahandusministeerium")
    copied = factories.OrganisationFactory(name="Riigikogu majanduskomisjon")
    set_recipients(
        submission=submission, addressees=[addressee], for_information=[copied], audit=False
    )

    answer = readers.opinion_statistics(specialist, year=2026, with_opinions=True)

    (row,) = [row for row in answer["opinions"] if row["title"] == "Teema A"]
    assert row["addressee"] == "Rahandusministeerium"


def test_by_addressee_counts_every_opinion_and_names_the_ones_without_one(specialist):
    """«Kellele saatis koda…» (accuracy audit A-2, 19.12.2026): where the opinions went,
    over the same opinions as `opinions_sent`. An imported opinion has no addressee on
    record and is counted under «Adressaat märkimata», never dropped; a copy is not one."""
    from app.submissions.models import Submission, SubmissionRecipient
    from app.submissions.services import set_recipients

    matter = factories.MatterFactory(owner=specialist, title="Teema A")
    submission = factories.send_opinion_through_services(matter, specialist)
    Submission.objects.filter(pk=submission.pk).update(
        sent_at=timezone.make_aware(dt.datetime(2026, 6, 1, 10, 0))
    )
    SubmissionRecipient.objects.filter(submission=submission).delete()
    set_recipients(
        submission=submission,
        addressees=[factories.OrganisationFactory(name="Kliimaministeerium")],
        for_information=[factories.OrganisationFactory(name="Riigikogu")],
        audit=False,
    )
    _sent(specialist, dt.date(2026, 7, 1))
    _sent(specialist, dt.date(2026, 8, 1))

    answer = readers.opinion_statistics(specialist, year=2026)

    assert answer["figures"]["opinions_sent"] == 3
    assert answer["by_addressee"] == [
        {"label": "Kliimaministeerium", "sent": 1},
        {"label": readers.NO_ADDRESSEE, "sent": 2},
    ]

"""`get_upcoming_deadlines`: what Koda owes in a window (docs/adr/0243 §2).

The reader is the work model's own answer (`app.matters.work_items`), narrowed by its own
definition of a deadline, so these tests hold the three things a client relies on: *which*
dates are deadlines, *who may see* each row, and that dates keep their kind.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.intelligence.enums import ImportantDateKind
from app.intelligence.services import add_important_date
from app.matters.enums import MatterDataClass
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from app.workflow.services import set_next_action
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


@pytest.fixture
def marko():
    return factories.UserFactory(display_name="Marko Mets", upn="marko.mets@example.invalid")


@pytest.fixture
def kati():
    return factories.UserFactory(display_name="Kati Kask", upn="kati.kask@example.invalid")


def _day(offset: int):
    return timezone.localdate() + timedelta(days=offset)


def _window(user, first=0, last=10, **kwargs):
    return readers.upcoming_deadlines(
        user, start=_day(first).isoformat(), end=_day(last).isoformat(), **kwargs
    )


def _owed(owner, title, in_days):
    """An open Matter with an unanswered `Arvamuse tähtaeg` in ``in_days`` days."""
    return factories.MatterFactory(
        owner=owner,
        title=title,
        response_deadline=_day(in_days),
        response_requested_at=timezone.now() - timedelta(days=20),
    )


def _titles(rows):
    return [row["matter"]["title"] for row in rows]


def test_the_three_kinds_of_deadline_are_listed_in_date_order(marko, kati):
    _owed(marko, "Arvamus", 5)
    important = factories.MatterFactory(owner=marko, title="Oluline")
    add_important_date(
        matter=important, title="Komisjoni tähtaeg", date_value=_day(2), period_end=_day(2)
    )
    step = factories.MatterFactory(owner=marko, title="Samm")
    set_next_action(
        matter=step,
        text="Koosta seisukoht",
        actor=marko,
        target_date=_day(3),
        responsible=marko,
    )

    answer = _window(kati)

    assert _titles(answer["deadlines"]) == ["Oluline", "Samm", "Arvamus"]
    kinds = [row["kind"] for row in answer["deadlines"]]
    assert kinds == ["important_deadline", "action_deadline", "opinion_deadline"]
    opinion = answer["deadlines"][2]
    assert opinion["date"]["certainty"] == "confirmed"
    assert opinion["date"]["date"] == _day(5).isoformat()
    assert opinion["responsible"] == "Marko Mets"
    assert opinion["url"].startswith("https://juristid.example.test/teemad/")
    assert answer["total"] == 3 and answer["has_more"] is False
    assert answer["deadlines"][1]["date"]["certainty"] == "planned"
    assert answer["deadlines"][1]["what"] == "Koosta seisukoht"


def test_a_wait_review_date_and_a_monitor_date_are_not_deadlines(marko):
    waiting = factories.MatterFactory(owner=marko, title="Ootame")
    set_next_action(
        matter=waiting,
        text="Ootame ministeeriumi vastust",
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=_day(2),
        actor=marko,
    )
    watching = factories.MatterFactory(owner=marko, title="Jälgime")
    set_next_action(
        matter=watching,
        text="Vaata uuesti",
        kind=ActionKind.MONITOR,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=_day(2),
        actor=marko,
    )

    assert _window(marko)["deadlines"] == []


def test_the_window_is_inclusive_and_excludes_what_lies_outside(marko):
    _owed(marko, "Esimene päev", 0)
    _owed(marko, "Viimane päev", 6)
    _owed(marko, "Hiljem", 7)

    answer = _window(marko, 0, 6)

    assert _titles(answer["deadlines"]) == ["Esimene päev", "Viimane päev"]


def test_a_period_is_not_listed_as_a_day_in_a_window_bounded_in_days(marko):
    matter = factories.MatterFactory(owner=marko, title="Kuu tähtaeg")
    today = timezone.localdate()
    first = today.replace(day=1)
    add_important_date(
        matter=matter,
        title="Kuu jooksul",
        date_value=first,
        period_end=(first + timedelta(days=31)).replace(day=1) - timedelta(days=1),
        date_precision=DatePrecision.MONTH,
    )

    assert _window(marko, -40, 40)["deadlines"] == []


def test_overdue_deadlines_are_listed_apart_and_can_be_left_out(marko):
    _owed(marko, "Hilinenud", -3)
    _owed(marko, "Tulemas", 2)

    answer = _window(marko)

    assert _titles(answer["deadlines"]) == ["Tulemas"]
    assert answer["overdue_total"] == 1
    [late] = answer["overdue"]
    assert late["matter"]["title"] == "Hilinenud"
    assert late["is_overdue"] is True and late["days_late"] == 3

    without = _window(marko, include_overdue=False)
    assert without["overdue"] == [] and without["overdue_total"] is None


def test_an_answered_opinion_is_no_longer_owed(marko):
    from app.documents.services import add_evidence_version
    from app.submissions.enums import SubmissionStatus

    # A deadline from before requests were tracked is discharged by a SENT opinion.
    matter = _owed(marko, "Vastatud", 2)
    type(matter).objects.filter(pk=matter.pk).update(response_requested_at=None)
    version = add_evidence_version(
        document=factories.DocumentFactory(matter=matter),
        content=b"%PDF-1.4\nArvamus",
        original_filename="arvamus.pdf",
        mime_type="application/pdf",
    )
    factories.SubmissionFactory(
        matter=matter,
        status=SubmissionStatus.SENT,
        sent_at=timezone.now(),
        final_version=version,
    )

    assert _window(marko)["deadlines"] == []


def test_an_open_do_step_stands_in_for_the_opinion_deadline_as_the_work_model_says(marko):
    """ADR 0050: a recorded `Järgmiseks` outranks `Arvamuse tähtaeg` as today's work."""
    matter = _owed(marko, "Juhendatud", 5)
    set_next_action(matter=matter, text="Koosta", actor=marko, target_date=_day(2))

    assert [row["kind"] for row in _window(marko)["deadlines"]] == ["action_deadline"]


def test_a_read_only_colleague_reads_the_same_deadlines(marko, reader):
    """docs/adr/0181: every business user reads the same register."""
    _owed(marko, "Arvamus", 2)

    assert _window(reader)["deadlines"] == _window(marko)["deadlines"]


def test_test_matters_are_left_out_unless_asked_for(marko):
    factories.MatterFactory(
        owner=marko,
        title="Proov",
        data_class=MatterDataClass.TEST,
        response_deadline=_day(2),
        response_requested_at=timezone.now() - timedelta(days=5),
    )
    _owed(marko, "Päris", 2)

    assert _titles(_window(marko)["deadlines"]) == ["Päris"]
    with_test = _window(marko, include_test_data=True)
    assert sorted(_titles(with_test["deadlines"])) == ["Proov", "Päris"]


def test_only_one_persons_matters_when_a_name_is_given(marko, kati):
    _owed(marko, "Markole", 2)
    _owed(kati, "Katile", 2)

    answer = _window(kati, responsible="marko")

    assert _titles(answer["deadlines"]) == ["Markole"]
    assert answer["filters"]["responsible"]["people_matched"] == ["Marko Mets"]
    assert _window(kati, responsible="Tundmatu")["deadlines"] == []


def test_parliamentary_dates_are_external_facts_and_never_koda_deadlines(marko, kati):
    matter = factories.MatterFactory(owner=marko, title="Eelnõu")
    add_important_date(
        matter=matter,
        title="Komisjoni istung",
        date_value=_day(3),
        period_end=_day(3),
        kind=ImportantDateKind.RK_COMMITTEE_SITTING,
    )

    answer = _window(kati)

    assert answer["deadlines"] == []
    assert answer["external_total"] == 1
    [row] = answer["external"]
    assert row["title"] == "Komisjoni istung" and row["informational"] is True
    assert row["matter"]["reference"] == matter.display_reference


def test_the_default_window_is_today_to_the_end_of_the_week(marko):
    answer = readers.upcoming_deadlines(marko)
    today = timezone.localdate()

    assert answer["from"] == today.isoformat()
    assert answer["to"] == (today + timedelta(days=6 - today.weekday())).isoformat()
    only_from = readers.upcoming_deadlines(marko, start="2026-12-07")
    assert only_from["to"] == "2026-12-13"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start": "2026-12-10", "end": "2026-12-01"}, "to must not be before from"),
        ({"start": "2026-01-01", "end": "2027-12-31"}, "at most 400 days"),
        ({"start": "07.12.2026"}, "from must be an ISO date"),
        ({"end": "2026-13-01"}, "to must be an ISO date"),
        ({"responsible": "M"}, "at least 2 characters"),
        ({"page": 0}, "page must be between 1 and 10"),
        ({"include_overdue": "yes"}, "must be true or false"),
    ],
)
def test_bad_arguments_are_refused_by_name(marko, kwargs, message):
    with pytest.raises(InvalidArgument, match=message):
        readers.upcoming_deadlines(marko, **kwargs)


def test_paging_holds_the_window_total(marko):
    for number in range(readers.DEADLINES_PER_PAGE + 3):
        _owed(marko, f"Teema {number:02d}", 1 + number % 5)

    first = _window(marko)
    second = _window(marko, page=2)

    assert first["total"] == readers.DEADLINES_PER_PAGE + 3
    assert len(first["deadlines"]) == readers.DEADLINES_PER_PAGE and first["has_more"] is True
    assert len(second["deadlines"]) == 3 and second["has_more"] is False


def test_an_administrator_without_a_business_role_reads_nothing(administrator):
    with pytest.raises(NotFound, match="No such record"):
        readers.upcoming_deadlines(administrator)


def test_a_restricted_matter_the_caller_does_not_take_part_in_lists_no_deadline(
    marko, administrator
):
    """A break-glass operator reads NORMAL content only (docs/adr/0181): the RESTRICTED Teema's
    deadline is in neither the rows, the overdue list nor the total; its participant sees it."""
    from app.core.enums import Visibility
    from tests.break_glass import grant_to

    secret = factories.MatterFactory(
        owner=marko,
        title="Salajane teema",
        visibility=Visibility.RESTRICTED,
        response_deadline=_day(3),
        response_requested_at=timezone.now() - timedelta(days=20),
    )
    _owed(marko, "Tavaline teema", 4)
    operator = grant_to(administrator)

    seen = _window(operator)
    assert _titles(seen["deadlines"]) == ["Tavaline teema"]
    assert secret.title not in str(seen)

    own = _window(marko)
    assert _titles(own["deadlines"]) == ["Salajane teema", "Tavaline teema"]

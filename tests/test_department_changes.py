"""*Muudatused* — the department-wide state-change read model (docs/adr/0159).

What this file pins:

* **each category is exactly its canonical events** — a person's act, on a
  current-work Teema, of the curated types and nothing else;
* **imported is not new** — a Teema copied in from the register is a coverage
  figure, never «Uued teemad», and system rows are counted aside;
* **the window is Tallinn's, both ends inclusive**, and the fortnight and the
  week start where Tehtud's parser says;
* **a custom range the reader typed is refused in words**, not silently
  replaced;
* **authorization before arithmetic** — a restricted Teema or a restricted step
  reaches neither a count nor a row for a reader who may not see it;
* **outputs are counted once** — the view carries Tehtud's own digest;
* **snapshots compare states and say when they are from**, or say there are
  none;
* **the queries are bounded** — more rows, the same number of queries.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.matters import department_changes as dc
from app.matters import department_dashboard as dd
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import change_stage, close_matter, reopen_matter
from app.matters.matter_create_services import create_imported_matter, create_matter
from app.reporting.selectors.snapshots import capture
from app.workflow.enums import ActionKind, DateSemantics, Disposition
from app.workflow.models import StageVocabulary
from app.workflow.services import (
    acknowledge_review,
    cancel_next_action,
    complete_next_action,
    set_next_action,
)
from tests import factories

pytestmark = pytest.mark.django_db

TALLINN = ZoneInfo("Europe/Tallinn")


def _rows_of(changes: dc.DepartmentChanges, key: str) -> list[dc.ChangeRow]:
    """One category's rows, off the detail table's first page (tests hold < 50)."""
    return [row for row in changes.detail.rows if row.category_key == key]


def _stage(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


def _category(changes: dc.DepartmentChanges, key: str) -> dc.CategoryResult:
    return next(result for result in changes.categories if result.key == key)


def _counts(changes: dc.DepartmentChanges) -> dict[str, int]:
    return {result.key: result.count for result in changes.categories}


def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, tzinfo=TALLINN)


@pytest.fixture
def today() -> date:
    return timezone.localdate()


# =========================================================================
# Category predicates
# =========================================================================


def test_every_category_is_its_own_canonical_events(department_head, specialist, other_specialist):
    matter = create_matter(title="Uus eelnõu", owner=specialist, actor=specialist)
    change_stage(matter=matter, stage=_stage("idea"), actor=specialist)
    change_stage(matter=matter, stage=_stage("consultation"), actor=specialist)
    assign_matter(matter=matter, owner=other_specialist, actor=department_head)
    action = set_next_action(matter=matter, text="Kirjuta arvamus", actor=other_specialist)
    complete_next_action(action=action, actor=other_specialist)
    second = set_next_action(matter=matter, text="Helista ministeeriumi", actor=other_specialist)
    cancel_next_action(action=second, actor=other_specialist)
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=other_specialist)
    reopen_matter(matter=matter, actor=other_specialist)

    changes = dc.build_changes(department_head)

    # «tegevused»: two set, one finished, one cancelled — and the closure, which
    # ended no open step, as its own one row (review of 2026-10-30).
    assert _counts(changes) == {
        "uued": 1,
        "hetkeseis": 2,
        "vastutaja": 1,
        "tegevused": 5,
        "taasavatud": 1,
    }
    breakdown = dict(_category(changes, "tegevused").breakdown)
    assert breakdown["määras järgmise tegevuse"] == 2
    assert breakdown["lõpetas järgmise tegevuse"] == 1
    assert breakdown["tühistas järgmise tegevuse"] == 1


def test_a_row_says_before_and_after_from_the_events_own_payload(department_head, specialist):
    matter = create_matter(title="Hetkeseisu teema", owner=None, actor=specialist)
    change_stage(matter=matter, stage=_stage("idea"), actor=specialist)
    change_stage(matter=matter, stage=_stage("consultation"), actor=specialist)
    assign_matter(matter=matter, owner=specialist, actor=department_head)

    changes = dc.build_changes(department_head)

    stage_rows = _rows_of(changes, "hetkeseis")
    assert [row.detail for row in stage_rows] == ["Idee → Kooskõlastusringil", "määramata → Idee"]
    assert stage_rows[0].actor_name == specialist.display_name
    assert stage_rows[0].matter_title == "Hetkeseisu teema"
    transfer = _rows_of(changes, "vastutaja")[0]
    assert transfer.detail == f"→ {specialist.display_name}"
    assert transfer.actor_name == department_head.display_name


def test_a_hand_over_names_both_people(department_head, specialist, other_specialist):
    matter = create_matter(title="Üleantav", owner=specialist, actor=specialist)
    assign_matter(matter=matter, owner=other_specialist, actor=department_head)

    row = _rows_of(dc.build_changes(department_head), "vastutaja")[0]

    assert row.detail == f"{specialist.display_name} → {other_specialist.display_name}"


def test_what_changes_no_state_is_not_counted(department_head, specialist, today):
    """A rename and a review are not this view's; a closure is one row.

    The title is not a state; «Vaatasin üle» confirms a step without moving it.
    A closure is Tehtud's *output* (closed now, closed in the window) and is
    read here as one *act* — «sulges teema», once, whatever it ended (ADR 0159
    §7, review of 2026-10-30) — never as a category of its own.
    """
    matter = create_matter(title="Vana pealkiri", owner=specialist, actor=specialist)
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_TITLE_CHANGED,
        matter=matter,
        actor=specialist,
        summary="Uus pealkiri",
    )
    waiting = set_next_action(
        matter=matter,
        text="Ootan vastust",
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=today + timedelta(days=3),
        actor=specialist,
    )
    acknowledge_review(action=waiting, actor=specialist, next_review_date=today + timedelta(days=9))
    other = create_matter(title="Suletav", owner=specialist, actor=specialist)
    close_matter(matter=other, disposition=Disposition.COMPLETED, actor=specialist)

    changes = dc.build_changes(department_head)

    assert _counts(changes) == {
        "uued": 2,
        "hetkeseis": 0,
        "vastutaja": 0,
        "tegevused": 2,
        "taasavatud": 0,
    }
    assert dict(_category(changes, "tegevused").breakdown)[dc.CLOSURE_VERB] == 1
    assert ChangeEventType.NEXT_ACTION_REVIEWED not in dc.CURATED_EVENT_TYPES
    assert ChangeEventType.MATTER_CLOSED not in dc.CURATED_EVENT_TYPES
    assert ChangeEventType.MATTER_TITLE_CHANGED not in dc.CURATED_EVENT_TYPES


def test_an_archive_row_is_not_current_work(department_head, specialist):
    archive = factories.ArchiveMatterFactory(title="Arhiivirida")
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_ASSIGNED,
        matter=archive,
        actor=specialist,
        payload={"from_name": None, "to_name": specialist.display_name},
    )

    assert dc.build_changes(department_head).total == 0


# =========================================================================
# Imported versus native
# =========================================================================


def test_an_imported_teema_is_coverage_and_never_new(department_head, specialist):
    create_matter(title="Siin loodud", owner=specialist, actor=specialist)
    create_imported_matter(
        title="Registrist imporditud",
        reference_year=2026,
        reference_number=901,
        record_mode="FULL",
        owner=specialist,
        stage=_stage("government"),
    )

    changes = dc.build_changes(department_head)

    assert [row.matter_title for row in _rows_of(changes, "uued")] == ["Siin loodud"]
    assert changes.coverage.imported_matters == 1
    # The import's own MATTER_CREATED has nobody behind it.
    assert changes.coverage.system_events == 1
    # Its stage began at a moment nobody recorded (docs/adr/0131 §3).
    assert changes.coverage.stage_start_unknown == 1


def test_a_person_working_on_an_imported_teema_is_a_change(department_head, specialist):
    imported = create_imported_matter(
        title="Imporditud, siis muudetud",
        reference_year=2026,
        reference_number=902,
        record_mode="FULL",
        owner=None,
    )
    assign_matter(matter=imported, owner=specialist, actor=department_head)

    changes = dc.build_changes(department_head)

    assert _counts(changes)["vastutaja"] == 1
    assert _counts(changes)["uued"] == 0


def test_a_batch_assignment_is_counted_aside(department_head, specialist):
    """The owner backfill writes MATTER_ASSIGNED with provenance and no actor."""
    imported = create_imported_matter(
        title="Tagantjärele omanik",
        reference_year=2026,
        reference_number=903,
        record_mode="FULL",
        owner=None,
    )
    assign_matter(matter=imported, owner=specialist, provenance={"source": "BACKFILL"})

    changes = dc.build_changes(department_head)

    assert _counts(changes)["vastutaja"] == 0
    assert changes.coverage.system_events == 2  # the creation and the backfill


# =========================================================================
# The window
# =========================================================================


def test_both_ends_of_the_window_are_inclusive_in_tallinn(department_head, specialist):
    matter = factories.MatterFactory(owner=specialist)
    start, end = date(2026, 3, 2), date(2026, 3, 8)
    moments = {
        "day before, last minute": _at(start - timedelta(days=1), time(23, 59)),
        "first day, first minute": _at(start, time(0, 0, 30)),
        "last day, last minute": _at(end, time(23, 59)),
        "day after, first minute": _at(end + timedelta(days=1), time(0, 0, 30)),
    }
    for label, moment in moments.items():
        ChangeEvent.objects.create(
            event_type=ChangeEventType.MATTER_STAGE_CHANGED,
            matter=matter,
            actor=specialist,
            occurred_at=moment,
            summary=label,
            payload={"from_label": "Idee", "to_label": label},
        )

    changes = dc.build_changes(
        department_head,
        {"periood": "vahemik", "alates": "02.03.2026", "kuni": "08.03.2026"},
        today=date(2026, 3, 20),
    )

    details = {row.detail for row in _rows_of(changes, "hetkeseis")}
    assert details == {"Idee → first day, first minute", "Idee → last day, last minute"}
    # 23:59 in Tallinn is 21:59 UTC the same day, and 00:00:30 is the previous
    # UTC day: a UTC `__date` would have moved both rows across the boundary.
    assert moments["first day, first minute"].astimezone(ZoneInfo("UTC")).date() < start


@pytest.mark.parametrize(
    ("key", "days"),
    [("7", 7), ("14", 14), ("30", 30), ("kvartal", 91), ("tundmatu", 7), ("", 7)],
)
def test_the_named_windows_are_tehtuds(key, days):
    today = date(2026, 10, 13)

    period, error = dc.changes_period({"periood": key}, today)

    assert error == ""
    # N days are N calendar dates ending today, both ends included.
    assert (period.start, period.end) == (today - timedelta(days=days - 1), today)
    # One parser: the same key gives Tehtud the same window.
    assert dd.period_from({"periood": key}, today) == period


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("10.10.2026", "01.10.2026", dc.CUSTOM_RANGE_REVERSED),
        ("31.02.2026", "01.03.2026", dc.CUSTOM_RANGE_UNREADABLE),
        ("eile", "01.03.2026", dc.CUSTOM_RANGE_UNREADABLE),
        ("", "01.03.2026", dc.CUSTOM_RANGE_INCOMPLETE),
        ("01.03.2026", "", dc.CUSTOM_RANGE_INCOMPLETE),
    ],
)
def test_a_custom_range_the_reader_typed_is_refused_in_words(start, end, message):
    today = date(2026, 10, 13)

    period, error = dc.changes_period({"periood": "vahemik", "alates": start, "kuni": end}, today)

    assert error == message
    assert period == dd.period_from({}, today)


def test_a_valid_custom_range_is_used_as_typed():
    period, error = dc.changes_period(
        {"periood": "vahemik", "alates": "2026-09-01", "kuni": "30.09.2026"}, date(2026, 10, 13)
    )

    assert error == ""
    assert (period.key, period.start, period.end) == (
        "vahemik",
        date(2026, 9, 1),
        date(2026, 9, 30),
    )


def test_a_one_day_range_is_a_window(department_head, specialist):
    matter = factories.MatterFactory(owner=specialist)
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_REOPENED,
        matter=matter,
        actor=specialist,
        occurred_at=_at(date(2026, 5, 4), time(12)),
    )

    changes = dc.build_changes(
        department_head, {"periood": "vahemik", "alates": "04.05.2026", "kuni": "04.05.2026"}
    )

    assert _counts(changes)["taasavatud"] == 1


def test_tehtuds_own_control_is_unchanged():
    assert [key for key, _ in dd.PERIOD_LABELS] == ["7", "30", "kvartal", "aasta"]


# =========================================================================
# Visibility
# =========================================================================


def test_a_restricted_teemas_changes_count_for_every_reader_and_reach_no_outsider(
    reader, specialist, department_head, administrator
):
    """docs/adr/0181: a READER counts what the owner counts; the outsider nothing."""
    hidden = create_matter(
        title="SALAJANE-TEEMA-311",
        owner=specialist,
        actor=specialist,
        visibility=Visibility.RESTRICTED,
    )
    change_stage(matter=hidden, stage=_stage("idea"), actor=specialist)
    set_next_action(matter=hidden, text="Peidetud samm", actor=specialist)
    create_matter(title="Avalik teema", owner=specialist, actor=specialist)

    for_reader = dc.build_changes(reader)
    for_owner = dc.build_changes(specialist)
    for_outsider = dc.build_changes(administrator)

    assert _counts(for_owner)["hetkeseis"] == 1
    assert _counts(for_owner)["uued"] == 2
    assert _counts(for_reader) == _counts(for_owner)
    titles = {row.matter_title for row in for_reader.detail.rows}
    assert "SALAJANE-TEEMA-311" in titles

    assert set(_counts(for_outsider).values()) == {0}
    assert not for_outsider.detail.rows


def test_a_restricted_step_on_an_ordinary_teema_reaches_every_reader_and_no_outsider(
    reader, specialist, administrator
):
    """docs/adr/0181: the override is a label between authorized readers."""
    matter = create_matter(title="Tavaline teema", owner=specialist, actor=specialist)
    action = set_next_action(matter=matter, text="SALAJANE-SAMM-312", actor=specialist)
    action.visibility_override = Visibility.RESTRICTED
    action.save(update_fields=["visibility_override"])

    assert _counts(dc.build_changes(reader))["tegevused"] == 1
    assert _counts(dc.build_changes(reader))["uued"] == 1
    assert _counts(dc.build_changes(specialist))["tegevused"] == 1
    assert set(_counts(dc.build_changes(administrator)).values()) == {0}


def test_coverage_counts_what_every_reader_may_see_and_nothing_for_an_outsider(
    reader, specialist, administrator
):
    """docs/adr/0181: a READER's coverage is the owner's; the outsider's is empty."""
    create_imported_matter(
        title="Peidetud import",
        reference_year=2026,
        reference_number=904,
        record_mode="FULL",
        visibility=Visibility.RESTRICTED,
        stage=_stage("government"),
    )

    def figures(user):
        coverage = dc.build_changes(user).coverage
        return (coverage.imported_matters, coverage.system_events, coverage.stage_start_unknown)

    assert figures(reader) == figures(specialist)
    assert figures(reader)[0] == 1
    assert figures(administrator) == (0, 0, 0)


# =========================================================================
# Outputs, empty state, links
# =========================================================================


def test_the_outputs_are_tehtuds_own_digest(department_head, specialist):
    matter = create_matter(title="Lõpetatav", owner=specialist, actor=specialist)
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=specialist)

    changes = dc.build_changes(department_head, {"periood": "14"})
    digest = dd.build_digest(department_head, changes.period)

    assert changes.outputs is not None
    assert (changes.outputs.sent, changes.outputs.closed, changes.outputs.victories) == (
        digest.sent,
        digest.closed,
        digest.victories,
    )
    assert changes.outputs.closed == 1


def test_an_empty_department_says_so_and_claims_no_coverage(department_head):
    changes = dc.build_changes(department_head)

    assert changes.is_empty
    assert changes.total == 0
    assert changes.detail.rows == []
    assert changes.coverage.recorded_since is None
    assert changes.coverage.starts_after(changes.period)
    assert not changes.snapshots.available


def test_a_window_before_the_first_recorded_act_is_marked_partial(department_head, specialist):
    create_matter(title="Esimene", owner=specialist, actor=specialist)
    today = timezone.localdate()

    changes = dc.build_changes(department_head, {"periood": "30"})

    assert changes.coverage.recorded_since == today
    assert changes.coverage.starts_after(changes.period)
    assert not changes.coverage.starts_after(dd.Period("vahemik", today, today))


def test_every_row_opens_its_teema(department_head, specialist):
    matter = create_matter(title="Lingitav", owner=specialist, actor=specialist)
    change_stage(matter=matter, stage=_stage("idea"), actor=specialist)

    changes = dc.build_changes(department_head)

    expected = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    rows = changes.detail.rows
    assert rows
    assert {row.url for row in rows} == {expected}


def test_a_long_list_is_paginated_and_counts_the_whole(department_head, specialist, monkeypatch):
    monkeypatch.setattr(dc, "PAGE_SIZE", 2)
    for number in range(3):
        create_matter(title=f"Teema {number}", owner=specialist, actor=specialist)

    first = dc.build_changes(department_head, {"liik": "uued"})
    second = dc.build_changes(department_head, {"liik": "uued", "leht": "2"})

    assert _category(first, "uued").count == 3
    assert first.detail.count == 3
    assert [row.matter_title for row in first.detail.rows] == ["Teema 2", "Teema 1"]
    assert [row.matter_title for row in second.detail.rows] == ["Teema 0"]
    assert first.detail.page.paginator.num_pages == 2


# =========================================================================
# Snapshots
# =========================================================================


def test_snapshots_compare_two_photographs_and_name_their_days(department_head, specialist):
    first = create_matter(title="Avatud kogu aeg", owner=specialist, actor=specialist)
    capture(on=date(2026, 9, 1))
    create_matter(title="Hiljem lisatud", owner=None, actor=specialist)
    capture(on=date(2026, 9, 10))
    assert first.is_open

    snapshots = dc.build_changes(
        department_head, {"periood": "vahemik", "alates": "03.09.2026", "kuni": "12.09.2026"}
    ).snapshots

    assert (snapshots.start_date, snapshots.end_date) == (date(2026, 9, 1), date(2026, 9, 10))
    figures = {
        figure.label: (figure.start, figure.end, figure.delta) for figure in snapshots.figures
    }
    assert figures == {"Avatud teemasid": (1, 2, 1), "Vastutajata teemasid": (0, 1, 1)}


def test_no_photograph_before_the_window_means_no_comparison(department_head, specialist):
    create_matter(title="Ainult hiljem", owner=specialist, actor=specialist)
    capture(on=date(2026, 9, 10))

    snapshots = dc.build_changes(
        department_head, {"periood": "vahemik", "alates": "03.09.2026", "kuni": "12.09.2026"}
    ).snapshots

    assert not snapshots.available
    assert snapshots.figures == []
    assert snapshots.end_date == date(2026, 9, 10)


def test_a_snapshot_of_a_restricted_teema_is_counted_for_a_reader_and_not_an_outsider(
    reader, specialist, department_head, administrator
):
    """docs/adr/0181: the READER counts what the head counts; the outsider nothing."""
    create_matter(
        title="Peidetud",
        owner=None,
        actor=specialist,
        visibility=Visibility.RESTRICTED,
    )
    capture(on=date(2026, 9, 1))
    capture(on=date(2026, 9, 10))

    def figures(user):
        snapshots = dc.build_changes(
            user, {"periood": "vahemik", "alates": "01.09.2026", "kuni": "10.09.2026"}
        ).snapshots
        assert snapshots.available
        return {figure.label: (figure.start, figure.end) for figure in snapshots.figures}

    assert figures(reader) == figures(department_head)
    assert figures(reader) != {
        "Avatud teemasid": (0, 0),
        "Vastutajata teemasid": (0, 0),
    }
    assert figures(administrator) == {
        "Avatud teemasid": (0, 0),
        "Vastutajata teemasid": (0, 0),
    }


# =========================================================================
# Bounded queries
# =========================================================================


def _queries(user) -> int:
    with CaptureQueriesContext(connection) as captured:
        dc.build_changes(user)
    return len(captured.captured_queries)


def test_more_changes_cost_no_more_queries(department_head, specialist, other_specialist):
    def busy(count: int) -> None:
        for number in range(count):
            matter = create_matter(title=f"Koormus {number}", owner=specialist, actor=specialist)
            change_stage(matter=matter, stage=_stage("idea"), actor=specialist)
            assign_matter(matter=matter, owner=other_specialist, actor=department_head)
            set_next_action(matter=matter, text=f"Samm {number}", actor=other_specialist)

    busy(2)
    few = _queries(department_head)
    busy(6)
    many = _queries(department_head)

    assert many == few
    # 30 since the amendment of 2026-10-30: the KPI cards (Tehtud's two output
    # counts, the work-state model for «Tähelepanu vajavad» / «Tähtaja
    # ületanud»), the per-person table and one page of the change table.
    # 37 measured since r101 (audit DATA-01/CODE-02): «Välja saadetud arvamused»
    # reads the one reader of sent opinions — its seven reads, once, shared with
    # Tehtud's digest — instead of two `Submission` counts. Still flat.
    # +1 since L-158 (live user test 10.12): the shared work model reads withdrawn-answer reviews.
    assert few <= 38


# =========================================================================
# The page — /osakond/muudatused/ (docs/adr/0159 §6)
# =========================================================================

PAGE = "/osakond/muudatused/"
OSAKOND = "/osakond/"


def _lend_management_view(person):
    person.capability_overrides = {
        **(person.capability_overrides or {}),
        "department.view_management": "allow",
    }
    person.save(update_fields=["capability_overrides"])
    return person


def test_the_route_is_where_the_adr_puts_it():
    assert reverse("matters:department_changes") == PAGE


def test_the_head_reads_the_page(client, department_head, specialist):
    matter = create_matter(title="Pealik näeb seda", owner=specialist, actor=specialist)
    change_stage(matter=matter, stage=_stage("idea"), actor=specialist)
    client.force_login(department_head)

    response = client.get(PAGE)

    assert response.status_code == 200
    body = response.content.decode()
    assert '<h1 class="ovhead__title">Muudatused</h1>' in body
    for result in response.context["page"].categories:
        assert f'data-category="{result.key}"' in body
        assert result.label.lower() in body
    # One row of the change table: the act, and «Enne» / «Pärast» in their own cells.
    assert "<td data-change>muutis hetkeseisu</td>" in body
    assert "<td data-before>määramata</td>" in body
    assert "<td data-after>Idee</td>" in body
    assert f"<td data-actor>{specialist.display_name}</td>" in body
    assert "data-kpis" in body and "data-people" in body and "data-detail" in body
    assert reverse("matters:matter_detail", kwargs={"pk": matter.pk}) in body
    assert "data-outputs" in body and "data-snapshots" in body
    # «Mida see ei näita» was removed by the owner (UX-004, 2026-11-26).
    assert "data-coverage" not in body and "Mida see ei näita" not in body
    assert "data-changes-empty" not in body


@pytest.mark.parametrize("who", ["specialist", "reader", "administrator"])
def test_anybody_else_is_refused_with_a_404(client, request, who):
    client.force_login(request.getfixturevalue(who))

    assert client.get(PAGE).status_code == 404


def test_nothing_is_built_before_the_refusal(client, specialist, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("built for somebody who may not open the page")

    monkeypatch.setattr("app.matters.department_views.build_changes", refuse)
    client.force_login(specialist)

    assert client.get(PAGE).status_code == 404


def test_a_reader_lent_the_view_opens_it_and_sees_the_restricted_teema_too(
    client, reader, specialist, administrator
):
    """docs/adr/0181: a READER reads RESTRICTED Teemas; an administrator lent the
    view still reads nothing."""
    create_matter(
        title="SALAJANE-TEEMA-411",
        owner=specialist,
        actor=specialist,
        visibility=Visibility.RESTRICTED,
    )
    create_matter(title="Avalik teema 411", owner=specialist, actor=specialist)
    client.force_login(_lend_management_view(reader))

    response = client.get(PAGE)

    assert response.status_code == 200
    body = response.content.decode()
    assert "Avalik teema 411" in body
    assert "SALAJANE-TEEMA-411" in body
    assert response.context["page"].categories[0].count == 2

    client.force_login(_lend_management_view(administrator))
    body = client.get(PAGE).content.decode()
    assert "Avalik teema 411" not in body
    assert "SALAJANE-TEEMA-411" not in body


class TestBehindTheSharedGate:
    PASSWORD = "muudatuste-lehe-test-parool"  # noqa: S105

    @pytest.fixture(autouse=True)
    def gate_mode(self, settings):
        from tests.gate import apply_shared_gate

        return apply_shared_gate(settings, self.PASSWORD)

    def test_a_session_with_no_persona_is_sent_to_choose_one(self, client):
        """docs/adr/0181: the page is `@login_required`, so a persona-less gate
        session is redirected to the persona chooser (it was a 404)."""
        response = client.post(reverse("accounts:shared_gate"), {"password": self.PASSWORD})
        assert response.status_code == 302

        refused = client.get(PAGE)
        assert refused.status_code == 302
        assert refused["Location"].startswith(reverse("accounts:choose_persona"))
        assert "Muudatused" not in refused.content.decode()


def test_the_empty_state_is_said_in_words(client, department_head):
    client.force_login(department_head)

    body = client.get(PAGE).content.decode()

    # Nothing was ever recorded, so the window's changes are unknown, not 0.
    assert "data-changes-unrecorded" in body
    assert "Sel perioodil muudatusi veel ei salvestatud." in body
    # The removed «Mida see ei näita» panel said this a second time (UX-004).
    assert "Ühtegi muudatust ei ole veel salvestatud." not in body
    assert "võrdlust ei ole" in body


def test_a_refused_range_says_why_and_keeps_what_was_typed(client, department_head):
    client.force_login(department_head)

    response = client.get(PAGE, {"periood": "vahemik", "alates": "10.10.2026", "kuni": "1.10.2026"})

    body = response.content.decode()
    assert dc.CUSTOM_RANGE_REVERSED in body
    assert 'value="10.10.2026"' in body and 'value="1.10.2026"' in body
    assert response.context["page"].period.key == dd.PERIOD_7
    assert not any(option.active for option in response.context["page"].period_options)


def test_the_fortnight_chip_selects_the_fortnight(client, department_head):
    client.force_login(department_head)

    response = client.get(PAGE, {"periood": "14"})

    options = {option.key: option.active for option in response.context["page"].period_options}
    assert options == {"7": False, "14": True, "30": False}
    assert 'href="?periood=14"' in response.content.decode()


def test_the_outputs_link_opens_tehtud_on_the_same_window(department_head):
    custom = dd.Period(dd.PERIOD_CUSTOM, date(2026, 9, 1), date(2026, 9, 30))

    assert dc.tehtud_url(custom) == (
        "/osakond/?vaade=osakond&periood=vahemik&alates=1.9.2026&kuni=30.9.2026&liik=koik#tehtud"
    )
    fortnight = dd.period_from({"periood": "14"}, date(2026, 10, 13))
    assert dc.tehtud_url(fortnight).startswith("/osakond/?vaade=osakond&periood=14&")


def test_the_link_from_tehtud_keeps_tehtuds_window():
    today = date(2026, 10, 13)

    assert dc.changes_url(dd.period_from({"periood": "30"}, today)) == f"{PAGE}?periood=30"
    # Every named window travels as its key now that Muudatused reads them all.
    quarter = dd.period_from({"periood": "kvartal"}, today)
    assert dc.changes_url(quarter) == f"{PAGE}?periood=kvartal"
    custom = dd.period_from({"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"})
    assert dc.changes_url(custom) == f"{PAGE}?periood=vahemik&alates=1.9.2026&kuni=30.9.2026"


def test_the_osakond_link_is_the_heads_alone(client, department_head, specialist):
    client.force_login(department_head)
    head_body = client.get(OSAKOND).content.decode()
    client.force_login(specialist)
    specialist_body = client.get(OSAKOND).content.decode()

    assert f'href="{PAGE}?periood=7">Muudatused →</a>' in head_body
    assert 'id="tehtud"' in head_body
    assert "Muudatused →" not in specialist_body
    assert PAGE not in specialist_body


def test_the_link_carries_the_window_tehtud_is_showing(client, department_head):
    client.force_login(department_head)

    body = client.get(OSAKOND, {"periood": "30"}).content.decode()

    assert f'href="{PAGE}?periood=30">Muudatused →</a>' in body


# =========================================================================
# N days are N calendar dates (docs/adr/0159 §5, round 2)
# =========================================================================

#: A Tuesday; «7 päeva» is then 7–13 October.
EDGE_TODAY = date(2026, 10, 13)


@pytest.mark.parametrize(
    ("key", "first", "days"),
    [
        ("7", date(2026, 10, 7), 7),
        ("14", date(2026, 9, 30), 14),
        ("30", date(2026, 9, 14), 30),
        ("kvartal", date(2026, 7, 15), 91),
        ("", date(2026, 10, 7), 7),
    ],
)
def test_n_days_are_n_calendar_dates_ending_today(key, first, days):
    period = dd.period_from({"periood": key}, EDGE_TODAY)

    assert (period.start, period.end) == (first, EDGE_TODAY)
    assert (period.end - period.start).days + 1 == days
    # Muudatused reads the same window from the same parser.
    assert dc.changes_period({"periood": key}, EDGE_TODAY)[0] == period


def test_the_bounds_state_both_included_dates():
    assert dd.period_from({"periood": "7"}, EDGE_TODAY).bounds == "7.10.2026–13.10.2026"
    custom = dd.period_from(
        {"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"}, EDGE_TODAY
    )
    assert custom.bounds == "1.9.2026–30.9.2026"


def _stage_event(matter, actor, moment: datetime, label: str) -> None:
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_STAGE_CHANGED,
        matter=matter,
        actor=actor,
        occurred_at=moment,
        summary=label,
        payload={"from_label": "Idee", "to_label": label},
    )


def _hetkeseis(user, params) -> set[str]:
    changes = dc.build_changes(user, params, today=EDGE_TODAY)
    return {row.detail.split(" → ", 1)[1] for row in _rows_of(changes, "hetkeseis")}


def test_muudatused_seven_days_stop_at_today_minus_six_in_tallinn(department_head, specialist):
    matter = factories.MatterFactory(owner=specialist)
    moments = {
        "t-7 last minute": _at(EDGE_TODAY - timedelta(days=7), time(23, 59)),
        "t-6 first minute": _at(EDGE_TODAY - timedelta(days=6), time(0, 0, 30)),
        "today last minute": _at(EDGE_TODAY, time(23, 59)),
    }
    for label, moment in moments.items():
        _stage_event(matter, specialist, moment, label)

    week = _hetkeseis(department_head, {"periood": "7"})
    fortnight = _hetkeseis(department_head, {"periood": "14"})

    assert week == {"t-6 first minute", "today last minute"}
    assert fortnight == set(moments)
    # 00:00:30 on t−6 in Tallinn is still t−7 in UTC: only a Tallinn-local
    # comparison puts it inside the week.
    utc = ZoneInfo("UTC")
    assert moments["t-6 first minute"].astimezone(utc).date() == EDGE_TODAY - timedelta(days=7)


def test_muudatused_custom_range_keeps_both_typed_ends(department_head, specialist):
    matter = factories.MatterFactory(owner=specialist)
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    for label, moment in {
        "before": _at(start - timedelta(days=1), time(23, 59)),
        "first": _at(start, time(0, 0, 30)),
        "last": _at(end, time(23, 59)),
        "after": _at(end + timedelta(days=1), time(0, 0, 30)),
    }.items():
        _stage_event(matter, specialist, moment, label)

    typed = _hetkeseis(
        department_head, {"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"}
    )

    assert typed == {"first", "last"}


def _entries(user, params) -> set[str]:
    digest = dd.build_digest(user, dd.period_from(params, EDGE_TODAY))
    return {row.text for row in digest.rows if row.kind == "entry"}


def _entry_on(specialist, title: str, moment: datetime) -> None:
    factories.EntryFactory(
        matter=factories.MatterFactory(owner=specialist, title=title),
        author=specialist,
        occurred_at=moment,
    )


def test_tehtud_seven_days_stop_at_today_minus_six_in_tallinn(department_head, specialist):
    _entry_on(specialist, "t-7 last minute", _at(EDGE_TODAY - timedelta(days=7), time(23, 59)))
    _entry_on(specialist, "t-6 first minute", _at(EDGE_TODAY - timedelta(days=6), time(0, 0, 30)))
    _entry_on(specialist, "today last minute", _at(EDGE_TODAY, time(23, 59)))

    assert _entries(department_head, {"periood": "7"}) == {"t-6 first minute", "today last minute"}
    assert _entries(department_head, {"periood": "14"}) == {
        "t-7 last minute",
        "t-6 first minute",
        "today last minute",
    }
    digest = dd.build_digest(department_head, dd.period_from({"periood": "7"}, EDGE_TODAY))
    assert digest.entries == 2


def test_tehtud_thirty_days_are_thirty_dates(department_head, specialist):
    _entry_on(specialist, "t-30", _at(EDGE_TODAY - timedelta(days=30), time(12, 0)))
    _entry_on(specialist, "t-29", _at(EDGE_TODAY - timedelta(days=29), time(12, 0)))

    assert _entries(department_head, {"periood": "30"}) == {"t-29"}


def test_tehtud_custom_range_keeps_both_typed_ends(department_head, specialist):
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    _entry_on(specialist, "before", _at(start - timedelta(days=1), time(23, 59)))
    _entry_on(specialist, "first", _at(start, time(0, 0, 30)))
    _entry_on(specialist, "last", _at(end, time(23, 59)))
    _entry_on(specialist, "after", _at(end + timedelta(days=1), time(0, 0, 30)))

    typed = {"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"}
    assert _entries(department_head, typed) == {"first", "last"}


def test_both_sections_print_the_dates_they_cover(client, department_head, today):
    client.force_login(department_head)
    expected = dd.period_from({"periood": "14"}, today).bounds

    tehtud = client.get(OSAKOND, {"periood": "14"}).content.decode()
    changes = client.get(PAGE, {"periood": "14"}).content.decode()

    assert f"data-period-bounds>{expected}</span>" in tehtud
    assert f"data-period-bounds>{expected}</span>" in changes
    assert expected.startswith(dd.format_estonian_date(today - timedelta(days=13)))


# =========================================================================
# One calculation for both pages; «Viimased 13 nädalat» (owner, 2026-10-13)
# =========================================================================

SAME_WINDOW_PARAMS = [
    {"periood": "7"},
    {"periood": "14"},
    {"periood": "30"},
    {"periood": "kvartal"},
    {"periood": "aasta"},
    {"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"},
]


@pytest.mark.parametrize("params", SAME_WINDOW_PARAMS, ids=lambda p: p["periood"])
def test_the_same_periood_gives_both_pages_the_same_bounds(params):
    tehtud = dd.period_from(params, EDGE_TODAY)
    changes, error = dc.changes_period(params, EDGE_TODAY)

    assert error == ""
    assert changes == tehtud
    assert changes.bounds == tehtud.bounds


@pytest.mark.parametrize("params", SAME_WINDOW_PARAMS, ids=lambda p: p["periood"])
def test_both_pages_render_the_same_bounds_for_one_periood(client, department_head, params):
    client.force_login(department_head)

    tehtud = client.get(OSAKOND, params).context["page"].digest.period
    changes = client.get(PAGE, params).context["page"].period

    assert (changes.key, changes.start, changes.end) == (tehtud.key, tehtud.start, tehtud.end)


def test_aasta_is_the_calendar_year_to_date():
    year = dd.period_from({"periood": "aasta"}, EDGE_TODAY)

    assert (year.start, year.end) == (date(2026, 1, 1), EDGE_TODAY)
    assert year.label == "Aasta"


def test_periood_kvartal_still_resolves_under_its_new_label(client, department_head, today):
    quarter = dd.period_from({"periood": "kvartal"}, EDGE_TODAY)
    assert quarter.key == dd.PERIOD_QUARTER == "kvartal"
    assert quarter.label == "Viimased 13 nädalat"
    assert (quarter.start, quarter.end) == (date(2026, 7, 15), EDGE_TODAY)
    assert (quarter.end - quarter.start).days + 1 == 91

    client.force_login(department_head)
    # Tehtud's own section: the rail's calendar has a «Kvartal» view of its own.
    tehtud = (
        client.get(OSAKOND, {"periood": "kvartal"})
        .content.decode()
        .split('id="tehtud"')[1]
        .split('class="ovbody__rail"')[0]
    )
    changes = client.get(PAGE, {"periood": "kvartal"}).content.decode()
    bounds = dd.period_from({"periood": "kvartal"}, today).bounds

    assert 'aria-current="true"' in tehtud
    assert "Viimased 13 nädalat</a>" in tehtud
    assert "Kvartal</a>" not in tehtud
    assert f"data-period-bounds>{bounds}</span>" in tehtud
    assert "<span data-period-label>Viimased 13 nädalat</span>" in changes
    assert f"data-period-bounds>{bounds}</span>" in changes


# =========================================================================
# Visual QA round 2c: coverage before recording, wrapping rows, the error form
# =========================================================================


def _recorded_from(specialist, day: date) -> None:
    """The department's first recorded act, on `day`."""
    _stage_event(factories.MatterFactory(owner=specialist), specialist, _at(day, time(12, 0)), "x")


def test_a_window_wholly_before_recording_is_unknown_not_zero(client, department_head, specialist):
    _recorded_from(specialist, date(2026, 9, 1))
    params = {"periood": "vahemik", "alates": "1.1.2001", "kuni": "2.1.2001"}

    changes = dc.build_changes(department_head, params, today=EDGE_TODAY)
    assert changes.unrecorded
    assert not changes.partial_coverage

    client.force_login(department_head)
    body = client.get(PAGE, params).content.decode()
    assert "Muudatuste arv teadmata" in body
    assert "data-changes-unrecorded" in body
    assert "Sel perioodil muudatusi veel ei salvestatud." in body
    # The coverage sentence lived in the removed panel (UX-004); the unknown
    # count above still says it, and `changes.unrecorded` is asserted above.
    assert "data-unrecorded" not in body and "data-partial" not in body
    assert "data-changes-empty" not in body
    assert "<b>0</b>" not in body.split('aria-label="Faktid"')[0]
    assert "<b>—</b> uued teemad" in body
    assert "määras järgmise tegevuse 0" not in body


def test_a_window_partly_before_recording_keeps_the_partial_wording(
    client, department_head, specialist
):
    _recorded_from(specialist, date(2026, 9, 1))
    params = {"periood": "vahemik", "alates": "1.8.2026", "kuni": "30.9.2026"}

    changes = dc.build_changes(department_head, params, today=EDGE_TODAY)
    assert changes.partial_coverage
    assert not changes.unrecorded

    client.force_login(department_head)
    body = client.get(PAGE, params).content.decode()
    # The partial-coverage sentence lived in the removed panel (UX-004);
    # `changes.partial_coverage` above is still computed.
    assert "data-partial" not in body and "data-unrecorded" not in body
    assert "osaliselt kaetud" not in body
    assert "Muudatuste arv teadmata" not in body
    assert "data-changes-unrecorded" not in body


def test_a_window_wholly_after_recording_began_is_fully_covered(
    client, department_head, specialist
):
    _recorded_from(specialist, date(2026, 9, 1))
    params = {"periood": "vahemik", "alates": "1.9.2026", "kuni": "30.9.2026"}

    changes = dc.build_changes(department_head, params, today=EDGE_TODAY)
    assert not changes.partial_coverage
    assert not changes.unrecorded

    client.force_login(department_head)
    body = client.get(PAGE, params).content.decode()
    assert "data-partial" not in body and "data-unrecorded" not in body
    assert "1 muudatus" in body
    assert "Muudatuste arv teadmata" not in body


def test_the_change_table_is_its_own_component_and_tehtud_keeps_its_rows(
    client, department_head, specialist
):
    """The per-category row lists are one table now (amendment of 2026-10-30);
    Tehtud's digest rows are unchanged."""
    matter = create_matter(title="Mähkimise teema", owner=specialist, actor=specialist)
    change_stage(matter=matter, stage=_stage("idea"), actor=specialist)
    factories.EntryFactory(matter=matter, author=specialist)
    client.force_login(department_head)

    changes = client.get(PAGE).content.decode()
    tehtud = client.get(OSAKOND).content.decode()

    assert '<table class="table chtable__detail">' in changes
    assert "uxdg__row" not in changes.split('aria-label="Faktid"')[0]
    assert "chtable__detail" not in tehtud
    assert "Mähkimise teema" in tehtud


def test_a_refused_range_draws_its_form_inline_not_in_a_popover(client, department_head):
    client.force_login(department_head)

    body = client.get(
        PAGE, {"periood": "vahemik", "alates": "10.10.2026", "kuni": "1.10.2026"}
    ).content.decode()

    assert "data-period-inline" in body
    assert "uxdg__periodbody" not in body
    assert body.index("data-period-error") < body.index("data-period-inline")
    assert body.count('name="alates"') == 1
    assert 'value="10.10.2026"' in body


def test_an_off_chip_window_is_shown_as_selected(client, department_head):
    client.force_login(department_head)

    quarter = client.get(PAGE, {"periood": "kvartal"})
    year = client.get(PAGE, {"periood": "aasta"})
    week = client.get(PAGE, {"periood": "7"})

    assert quarter.context["page"].off_chip and year.context["page"].off_chip
    assert not week.context["page"].off_chip
    selected = re.compile(
        r'<summary class="uxchip uxchip--dashed is-selected"\s+aria-current="true">\s*'
        r"Viimased 13 nädalat\s*</summary>"
    )
    assert selected.search(quarter.content.decode())
    assert "Vali periood…" in week.content.decode()


def test_the_custom_chip_and_cross_year_rows_carry_the_year(department_head, specialist):
    matter = factories.MatterFactory(owner=specialist)
    _stage_event(matter, specialist, _at(date(2025, 12, 30), time(12, 0)), "vana aasta")
    params = {"periood": "vahemik", "alates": "1.12.2025", "kuni": "31.1.2026"}

    changes = dc.build_changes(department_head, params, today=EDGE_TODAY)
    this_week = dc.build_changes(department_head, {"periood": "7"}, today=EDGE_TODAY)

    assert changes.row_date_format == "j.n.Y"
    assert this_week.row_date_format == "j.n"
    assert changes.period.bounds == "1.12.2025–31.1.2026"

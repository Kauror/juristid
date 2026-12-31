"""PK-09: the same answers in fewer statements (PERF-06, -07, -09, -11, -12).

Every change here is a cost change and nothing else, so every test states the
equality first — the new read against the old one, on a world that holds the
populations the old reads distinguished (TEST and RESTRICTED Teemad, a deleted
Teema, unowned work, read and future items) — and only then the budget.
"""

from __future__ import annotations

import io
import re
import uuid
import zipfile
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.core import reference_data
from app.core.enums import Visibility
from app.core.xlsx_safety import SheetWriter, info_sheet, new_workbook, workbook_bytes
from app.legacy_import import postipoiss
from app.legacy_import.postipoiss_models import PairingTier, PostipoissLetter, PostipoissPairing
from app.matters import register_columns, register_export
from app.matters.assignment_services import assign_matter
from app.matters.enums import MatterDataClass, MatterOrigin
from app.matters.models import Matter
from app.notifications import deadlines, inbox, personal
from app.notifications import selectors as commencement
from app.notifications.models import PersonalReminder
from app.notifications.services import reconcile_commencement_reminders
from app.register_watch import candidate_notices, notices
from app.register_watch.models import (
    CandidateNotice,
    RegisterNotice,
    TargetOrigin,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.riigikogu import cycle
from app.riigikogu.models import RunStatus, StageRun
from tests import factories

pytestmark = pytest.mark.django_db


def _statements(call) -> tuple[object, int]:
    with CaptureQueriesContext(connection) as captured:
        answer = call()
    return answer, len(captured)


def _deleted(matter: Matter) -> Matter:
    """A tombstone (docs/adr/0096 §4): the manager no longer hands it out."""
    Matter.objects.filter(pk=matter.pk).update(deleted_at=timezone.now())
    return matter


# ---------------------------------------------------------------------------
# PERF-06 — Ajaloolised kirjad: one visibility read per page
# ---------------------------------------------------------------------------


def _pairings(count: int, matters: list[Matter | None]) -> None:
    for index in range(count):
        letter = PostipoissLetter.objects.create(
            kirja_id=f"V2014-{index:04d}",
            year=2014,
            register_row=index,
            title=f"Kiri {index}",
            package_sha256="0" * 64,
        )
        PostipoissPairing.objects.create(
            letter=letter,
            tier=PairingTier.C,
            suggested_matter=matters[index % len(matters)],
            matter=matters[(index + 1) % len(matters)],
        )


@pytest.fixture
def letter_teemad():
    return [
        factories.MatterFactory(title="Nähtav kirjateema"),
        factories.MatterFactory(title="Piiratud kirjateema", visibility=Visibility.RESTRICTED),
        factories.MatterFactory(title="Testi kirjateema", data_class=MatterDataClass.TEST),
        _deleted(factories.MatterFactory(title="Kustutatud kirjateema")),
        None,
    ]


@pytest.mark.parametrize("who", ["specialist", "reader", "administrator"])
def test_one_read_answers_what_visible_matter_answered_row_by_row(request, letter_teemad, who):
    user = request.getfixturevalue(who)
    # The deleted one as `select_related` hands it over: the row still points at it.
    rows = letter_teemad

    expected = {m.pk for m in rows if m is not None and postipoiss.visible_matter(user, m)}

    assert postipoiss.visible_matter_ids(user, rows) == expected
    if who != "administrator":
        assert len(expected) == 3  # normal, restricted, TEST — never the deleted one
    else:
        assert expected == set()  # technical administration is not business read


def test_the_letters_page_shows_only_teemad_the_reader_may_see(client, specialist, letter_teemad):
    _pairings(5, letter_teemad)
    client.force_login(specialist)

    body = client.get(reverse("haldus:letters")).content.decode()

    assert "Nähtav kirjateema" in body and "Piiratud kirjateema" in body
    assert "Kustutatud kirjateema" not in body


def test_the_letters_page_costs_the_same_for_ten_rows_and_fifty(client, specialist, letter_teemad):
    """PERF-06: was one `visible_to` read per suggested and per chosen Teema (60 statements)."""
    client.force_login(specialist)
    _pairings(10, letter_teemad)
    response, ten = _statements(lambda: client.get(reverse("haldus:letters")))
    assert response.status_code == 200
    PostipoissPairing.objects.all().delete()
    PostipoissLetter.objects.all().delete()
    _pairings(50, letter_teemad)
    response, fifty = _statements(lambda: client.get(reverse("haldus:letters")))

    assert response.status_code == 200
    assert fifty == ten
    assert fifty <= LETTERS_BUDGET, f"the letters page cost {fifty} statements"


#: Measured 11 for a specialist on a page of 50 (was 60 at r99, audit PERF-06).
LETTERS_BUDGET = 11


# ---------------------------------------------------------------------------
# PERF-09 — the bell: the six counts in one statement
# ---------------------------------------------------------------------------


def _old_count(user, day) -> int:
    """`inbox_count` as r102 computed it: six round trips, one per source."""
    return (
        inbox.deadline_rows(user, day).count()
        + commencement.unresolved_count(user, today=day)
        + inbox._assignment_queryset(user).count()
        + personal.due_unread(user, day).count()
        + notices.due_unread(user).count()
        + candidate_notices.due_unread(user).count()
    )


def _per_source(user, day) -> list[int]:
    return [
        inbox.deadline_rows(user, day).count(),
        commencement.unresolved_count(user, today=day),
        inbox._assignment_queryset(user).count(),
        personal.due_unread(user, day).count(),
        notices.due_unread(user).count(),
        candidate_notices.due_unread(user).count(),
    ]


@pytest.fixture
def bell_world(specialist, department_head, other_specialist):
    """Every source, on NORMAL, RESTRICTED, TEST and deleted Teemad, read and unread."""
    today = timezone.localdate()
    owner = specialist
    normal = factories.MatterFactory(owner=owner, response_deadline=today, title="Tavaline")
    restricted = factories.MatterFactory(
        owner=owner,
        response_deadline=today + timedelta(days=3),
        visibility=Visibility.RESTRICTED,
        title="Piiratud",
    )
    test_row = factories.MatterFactory(
        owner=owner, response_deadline=today, data_class=MatterDataClass.TEST, title="Test"
    )
    gone = factories.MatterFactory(owner=owner, response_deadline=today, title="Kustutatud")
    colleague = factories.MatterFactory(
        owner=other_specialist, response_deadline=today, title="Kolleegi"
    )
    unowned = factories.MatterFactory(
        owner=None, title="Vastutajata", visibility=Visibility.RESTRICTED
    )
    for matter in (normal, test_row, unowned, colleague):
        factories.EffectiveDateFactory(matter=matter, date_value=today, period_end=today)
    deadlines.reconcile_deadline_notifications(today)
    reconcile_commencement_reminders(today)
    handed = factories.MatterFactory(owner=None, title="Üle antud")
    assign_matter(matter=handed, owner=owner, actor=department_head)
    for matter, day, read in (
        (normal, today, False),
        (test_row, today, False),
        (restricted, today, True),
        (restricted, today + timedelta(days=5), False),
        (colleague, today, False),
    ):
        PersonalReminder.objects.create(
            recipient=matter.owner,
            matter=matter,
            remind_on=day,
            read_at=timezone.now() if read else None,
        )
    for matter in (restricted, test_row, gone):
        target = WatchTarget.objects.create(
            matter=matter,
            source=WatchSource.HTM_REGISTER,
            identifier=f"t-{matter.pk}",
            origin=TargetOrigin.TITLE,
        )
        WatchFinding.objects.create(
            target=target, matter=matter, external_id=f"doc:{matter.pk}", title="Uus dokument"
        )
        RegisterNotice.objects.create(recipient=owner, matter=matter, documents=1)
    CandidateNotice.objects.create(recipient=department_head, agendas=1)
    CandidateNotice.objects.create(recipient=owner, agendas=1)
    _deleted(gone)
    return today


@pytest.mark.parametrize(
    "who", ["specialist", "department_head", "other_specialist", "reader", "administrator"]
)
def test_the_bell_count_is_the_sum_of_the_six_old_counts(request, bell_world, who):
    user = request.getfixturevalue(who)

    assert inbox.inbox_count(user, bell_world) == _old_count(user, bell_world)


def test_the_world_exercises_every_source(
    specialist, department_head, other_specialist, bell_world
):
    """So the equality above is not 0 == 0 for some source."""
    per_person = [
        _per_source(user, bell_world) for user in (specialist, department_head, other_specialist)
    ]
    assert all(any(counts[i] for counts in per_person) for i in range(6)), per_person
    assert inbox.inbox_count(specialist, bell_world) == sum(per_person[0]) > 5


def test_the_bell_asks_one_statement_for_its_number(specialist, department_head, bell_world):
    """PERF-09: the six source counts were six statements; now one, plus the preferences."""
    for user in (specialist, department_head):
        _, cost = _statements(lambda u=user: inbox.inbox_count(u, bell_world))
        assert cost <= BELL_BUDGET, f"the bell's number cost {cost} statements for {user.role}"


def test_the_bell_view_stays_inside_its_budget(client, specialist, bell_world):
    client.force_login(specialist)

    response, cost = _statements(lambda: client.get(reverse("notifications:bell")))

    assert response.status_code == 200
    assert cost <= BELL_VIEW_BUDGET, f"/teavitused/kell/ cost {cost} statements"


#: Measured 3: the count is one statement, after the reader's notification
#: preferences and settings (two reads `deadline_rows` already made).
#: r99 audit: eight for the count, ten for the view.
BELL_BUDGET = 3
#: Measured 5: the count plus the session and user reads of any signed-in request.
BELL_VIEW_BUDGET = 5


def test_an_empty_inbox_is_zero_without_a_statement_for_nobody(administrator):
    """Every population is `.none()` for a technical administrator: nothing to send."""
    count, cost = _statements(lambda: inbox.count_together(Matter.objects.none()))

    assert count == 0 and cost == 0
    assert inbox.inbox_count(administrator) == 0


# ---------------------------------------------------------------------------
# PERF-11 — the whole-register export: the same file, fewer statements, streamed
# ---------------------------------------------------------------------------


def _r102_full_workbook(user, *, now):
    """The r102 loop, kept as the oracle: one sheet at a time, chunked per sheet."""
    today = timezone.localtime(now).date()
    years, unknown = register_export._year_groups(user)
    cells = [*register_export._IDENTITY, *register_columns.xlsx_cells(register_export.ALL_KEYS)]
    workbook = new_workbook()
    info_sheet(
        workbook,
        register_export.INFO_SHEET,
        register_export._full_info_lines(user, now, years, unknown),
    )
    leading = [register_export._identity_getter(cell) for cell in register_export._IDENTITY]
    for year, ids in years.items():
        register_export._write(
            SheetWriter(workbook, str(year), register_export._sheet_columns(cells)),
            user,
            ids,
            register_export.ALL_KEYS,
            register_columns.xlsx_cells(register_export.ALL_KEYS),
            leading=leading,
            today=today,
        )
    register_export._write(
        SheetWriter(
            workbook, register_export.UNKNOWN_YEAR_SHEET, register_export._sheet_columns(cells)
        ),
        user,
        unknown,
        register_export.ALL_KEYS,
        register_columns.xlsx_cells(register_export.ALL_KEYS),
        leading=leading,
        today=today,
    )
    return workbook


_STAMPS = re.compile(rb"<dcterms:(created|modified)[^>]*>[^<]*</dcterms:\1>")


def _parts(data: bytes) -> dict[str, bytes]:
    """Every part of the package, byte for byte — the clock stamps in core.xml aside.

    openpyxl stamps the save time into ``docProps/core.xml`` and into each zip
    entry's header, so two saves a second apart differ there and nowhere else.
    """
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    parts["docProps/core.xml"] = _STAMPS.sub(b"", parts["docProps/core.xml"])
    return parts


@pytest.fixture
def export_world(specialist):
    rows = []
    for index in range(14):
        rows.append(
            factories.MatterFactory(
                title=f"Ekspordi teema {index}",
                reporting_year=2020 + index % 4,
                reference_year=2020 + index % 4,
                visibility=Visibility.RESTRICTED if index % 5 == 0 else Visibility.NORMAL,
            )
        )
    factories.MatterFactory(title='=HYPERLINK("x")', reporting_year=2021, reference_year=2021)
    factories.MatterFactory(title="Juhtmärk\x0bpealkirjas", reporting_year=None)
    factories.MatterFactory(title="OneNote'ist", origin=MatterOrigin.LEGACY_ONENOTE)
    factories.MatterFactory(title="Testkirje", data_class=MatterDataClass.TEST, reporting_year=2021)
    _deleted(factories.MatterFactory(title="Kustutatud kirje", reporting_year=2021))
    return rows


@pytest.mark.parametrize("chunk", [3, 400])
def test_the_full_export_is_the_file_r102_wrote(monkeypatch, specialist, export_world, chunk):
    """Chunks across sheet boundaries (3) and one chunk for everything (400)."""
    monkeypatch.setattr(register_export, "CHUNK", chunk)
    now = timezone.now()

    current, rows = register_export.full_workbook(specialist, now=now)
    current_bytes = workbook_bytes(current)
    oracle_bytes = workbook_bytes(_r102_full_workbook(specialist, now=now))

    assert rows == 17  # 14 + formula + control character + other origin; no TEST, no deleted
    assert _parts(current_bytes) == _parts(oracle_bytes)


def test_the_full_export_costs_the_same_however_many_years_it_spans(specialist):
    """PERF-11: a chunk per year cost a round of statements per year (225 for 612 rows)."""
    one_year = [factories.MatterFactory(reporting_year=2026) for _ in range(12)]
    _, few = _statements(lambda: register_export.full_workbook(specialist))
    for index, matter in enumerate(one_year):
        Matter.objects.filter(pk=matter.pk).update(reporting_year=2014 + index)
    _, many = _statements(lambda: register_export.full_workbook(specialist))

    assert many == few, (few, many)


def test_the_full_export_streams_the_same_bytes_with_the_same_headers(client, specialist):
    factories.MatterFactory(title="Voogedastatav", reporting_year=2026)
    client.force_login(specialist)

    response = client.get(reverse("matters:export_full"))

    assert response.status_code == 200 and response.streaming
    data = b"".join(response.streaming_content)
    response.close()
    assert data.startswith(b"PK")
    assert response["Content-Type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Disposition"].startswith('attachment; filename="Teemad_koik_andmed_')
    assert int(response["Content-Length"]) == len(data)


# ---------------------------------------------------------------------------
# PERF-12 — reference data in two reads; Riigikogu health in two
# ---------------------------------------------------------------------------


def _r102_health():
    """The r102 per-stage reads, kept as the oracle."""
    answers = []
    for stage in cycle.ORDER:
        attempt = StageRun.objects.filter(stage=stage).order_by("-started_at").first()
        success = (
            StageRun.objects.filter(stage=stage, status=RunStatus.SUCCEEDED)
            .order_by("-started_at")
            .first()
        )
        answers.append((attempt and attempt.pk, success and success.pk))
    return answers


def _run(stage, status, minutes_ago):
    started = timezone.now() - timedelta(minutes=minutes_ago)
    return StageRun.objects.create(
        cycle=uuid.uuid4(),
        stage=stage,
        status=status,
        started_at=started,
        finished_at=started,
        window_end=started.date(),
    )


def test_riigikogu_health_reads_each_stages_latest_runs_in_two_statements(settings):
    stages = list(cycle.ORDER)
    _run(stages[0], RunStatus.SUCCEEDED, 300)
    _run(stages[0], RunStatus.FAILED, 10)
    _run(stages[1], RunStatus.SUCCEEDED, 20)
    _run(stages[1], RunStatus.PARTIAL, 400)
    _run(stages[2], RunStatus.FAILED, 30)

    health, cost = _statements(cycle.health)

    assert cost <= 2, f"cycle.health cost {cost} statements (was two per stage)"
    assert [
        (row.last_attempt and row.last_attempt.pk, row.last_success and row.last_success.pk)
        for row in health
    ] == _r102_health()
    assert [row.stage for row in health] == stages


def test_the_reference_plan_reads_organisations_in_two_statements():
    from app.organisations.models import Organisation, OrganisationAlias
    from app.organisations.reference_data import PUBLIC_REFERENCE_ORGANISATIONS

    first, second, third = PUBLIC_REFERENCE_ORGANISATIONS[:3]
    # Present by name; present through an alias only; and an alias of the
    # first held by another row (claimed elsewhere); two rows sharing a name.
    present = Organisation.objects.create(name=first.name)
    aliased = Organisation.objects.create(name="Teine kirjapilt")
    OrganisationAlias.objects.create(organisation=aliased, alias=second.name)
    if first.aliases:
        OrganisationAlias.objects.create(organisation=aliased, alias=first.aliases[0])
    Organisation.objects.create(name=third.name)
    Organisation.objects.create(name=third.name)

    findings, cost = _statements(reference_data._resolve_organisations)

    assert cost <= 2, f"the organisation check cost {cost} statements (67 at r99)"
    by_name = {finding.name: finding for finding in findings}
    assert by_name[first.name].action == reference_data.ORG_PRESENT
    assert by_name[second.name].action == reference_data.ORG_PRESENT
    assert "Teine kirjapilt" in by_name[second.name].detail
    assert by_name[third.name].action == reference_data.ORG_CONFLICT
    assert by_name[third.name].detail.startswith("2 organisatsiooni")
    if first.aliases:
        assert first.aliases[0] in by_name[first.name].aliases_claimed_elsewhere
    assert present.pk


# ---------------------------------------------------------------------------
# PERF-07 — Statistika: one grouped aggregate per figure family
# ---------------------------------------------------------------------------


def _r102_document_figures(context):
    """Each card's own ``COUNT`` of the visible versions, as r102 asked them."""
    from app.documents.enums import ExtractionState as S
    from app.reporting.selectors import documents

    versions = documents.visible_versions(context)
    return {
        "eligible": documents.openable(context).count(),
        "success": versions.filter(extraction_state=S.DONE).count(),
        "pending": versions.filter(extraction_state__in=(S.PENDING, S.PROCESSING)).count(),
        "intake": documents.read_at_intake(context).count(),
        "failed": versions.filter(extraction_state=S.FAILED).count(),
        "not_applicable": versions.filter(extraction_state=S.NOT_APPLICABLE).count(),
        "population": versions.count(),
    }


@pytest.mark.parametrize("who", ["martin", "administrator"])
def test_the_document_cards_answer_what_their_own_counts_answered(
    request, world, reporting_context, who
):
    from app.reporting.selectors import documents

    viewer = getattr(world, who) if who == "martin" else request.getfixturevalue(who)
    old = _r102_document_figures(reporting_context(viewer))
    context = reporting_context(viewer)

    new = {
        "eligible": documents.extraction_eligible(context).value,
        "success": documents.extraction_success(context).value,
        "pending": documents.extraction_pending(context).value,
        "intake": documents.extraction_intake_read(context).value,
        "failed": documents.extraction_failed(context).value,
        "not_applicable": documents.extraction_not_applicable(context).value,
        "population": documents.extraction_success(context).population_count,
    }
    assert new == old
    segments = {segment.label: segment.value for segment in documents.extraction_states(context)}
    assert segments == {
        "Eraldatud": old["success"],
        "Järjekorras": old["pending"],
        "Loetud teema loomisel": old["intake"],
        "Ei kohaldu": old["not_applicable"],
        "Ebaõnnestus": old["failed"],
    }
    coverage = documents.searchable_document_coverage(context)
    assert (coverage.eligible_count, coverage.coverage_count) == (old["eligible"], old["success"])
    if who == "martin":
        assert len({value for value in old.values() if value}) > 2  # the world is not all zeros


@pytest.mark.parametrize("who", ["martin", "administrator"])
def test_the_file_type_bars_answer_what_their_own_counts_answered(
    request, world, reporting_context, who
):
    from django.db.models import Sum

    from app.documents.pending import megabytes
    from app.reporting.selectors import historical

    viewer = getattr(world, who) if who == "martin" else request.getfixturevalue(who)
    context = reporting_context(viewer)
    resources = historical.visible_resources(context)
    old = {}
    for type_key in (*historical.FILE_TYPE_EXTENSIONS, historical.OTHER_TYPE):
        subset = resources.filter(historical.file_type_q(type_key))
        if subset.count():
            old[type_key] = (
                subset.count(),
                megabytes(subset.aggregate(total=Sum("size_bytes"))["total"] or 0),
            )

    result = historical.historical_resources_by_type(context)

    assert {s.label: (s.value, s.note) for s in result.segments} == old
    assert result.value == resources.count()
    if who == "martin":
        assert len(old) > 1


def test_the_haldus_index_reads_reference_data_and_riigikogu_health_once_each(client, settings):
    """PERF-12 on the page: 67 organisation and 14 run statements at r99, 181 in all."""
    from tests.admin_session import apply_admin_gate, technical_admin, verified

    apply_admin_gate(settings)
    admin, secret = technical_admin()
    verified(client, admin, secret)

    with CaptureQueriesContext(connection) as captured:
        assert client.get(reverse("haldus:index")).status_code == 200

    statements = [query["sql"] for query in captured.captured_queries]
    assert sum('"organisations_organisation"' in sql for sql in statements) <= 2
    assert sum('"riigikogu_stagerun"' in sql for sql in statements) <= 2
    assert len(statements) <= HALDUS_INDEX_BUDGET, f"/haldus/ cost {len(statements)} statements"


#: Measured 99 for a verified technical administrator (176 before PK-09 on the
#: same world; the audit's 181). The rest is outside PK-09's files. 100 since
#: ADR 0256: the «Tarkvara versioonid» line reads the newest hand-over once. 101 since
#: ADR 0275: the menu asks once whether an updater has ever reported here. 102 since ADR 0213
#: §18: the Lovable line reads the newest list of left-out topics once.
HALDUS_INDEX_BUDGET = 102

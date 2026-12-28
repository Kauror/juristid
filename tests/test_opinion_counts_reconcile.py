"""One sent-opinion count on every surface (r101; audit J-01, J-04, J-30).

ADR 0214 §6: every «arvamust välja» / «saadetud arvamused» figure reads the one
reader, `reporting.opinions.opinion_facts`. The r99 audit found Osakond's
Tehtud and Muudatused, Tegevus's CSV, the report builder and the MCP Teema
snapshot counting `Submission` rows only (DATA-01, DATA-02, DATA-05, CODE-02,
CODE-03): production showed 0 sent this week in Tehtud beside 5 in the strip
on the same page.

One synthetic world holds every kind of record the reader knows — a native
`Koja arvamus`, a request ended as answered without a document, the register's
imported «välja saadetud», a Postipoiss letter and the register's statement of
the same act a few days apart, two opinions on one Teema, a hand-over after a
send, and a send either side of the year boundary in Tallinn — and the expected
count is worked out here from the fixture's own dates, not from the reader.
Every surface must print that number.

Attribution is asserted as the accepted ADRs state it today: Minu statistika
credits the sender, else the owner on the day (ADR 0223 §2); Osakond's team
table and the Minu asjad foldout credit the Teema's current owner (ADR 0214 §4,
ADR 0223 §1 and §9). Moving the latter to the sender is an owner decision
(J-04, `_worklogs/overnight-2026-11-29-30/decisions/J-04.md`), so a change to
either rule must change this test deliberately.

And the department-wide facts are built once per request (audit PERF-01): no
persistent cache, the page's one read passed down.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.matters import department as dep
from app.matters import department_changes as dc
from app.matters import department_dashboard as dd
from app.matters import my_statistics as ms
from app.matters import work_items as wi
from app.matters.assignment_services import assign_matter
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.models import MatterResponseDeadline
from app.matters.my_work import build_my_work
from app.mcp_server import readers
from app.reporting import opinions
from app.reporting.report_builder import sources as rb
from app.submissions.enums import SubmissionStatus
from tests import factories

pytestmark = pytest.mark.django_db

TALLINN = ZoneInfo("Europe/Tallinn")


def _local(day: date, hour: int, minute: int = 0) -> dt.datetime:
    """A moment on ``day`` in Tallinn, as an aware time."""
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=TALLINN)


@dataclass
class World:
    today: date
    head: Any
    sender: Any
    colleague: Any
    teemad: list[Any]
    #: Every opinion the world holds, as (day, credited person) — worked out by hand.
    expected: list[tuple[date, Any]]
    #: The Teema handed over after its opinion went out.
    handed_over: Any


@pytest.fixture
def world(capture_evidence, department_head) -> World:
    today = timezone.localdate()
    year_start = date(today.year, 1, 1)
    sender = factories.UserFactory(display_name="Saatja Sander")
    colleague = factories.UserFactory(display_name="Kolleeg Kati")

    def send(matter, at, *, by=None, channel="", title="Arvamus"):
        version = capture_evidence(matter, b"%PDF-1.4 r101", f"{title}.pdf", "application/pdf")
        return factories.SubmissionFactory(
            matter=matter,
            title=title,
            status=SubmissionStatus.SENT,
            sent_at=at,
            final_version=version,
            sent_by=by,
            channel=channel,
        )

    def imported(matter, sent_on):
        at = dt.datetime(2026, 11, 11, 3, 0, tzinfo=dt.UTC)
        run = LovableSyncRun.objects.create(
            run_key=f"r101-{uuid.uuid4().hex[:12]}",
            trigger=SyncTrigger.SCHEDULED,
            mode=SyncMode.APPLY,
            started_at=at,
            mapping_version="lovable-sync/test",
        )
        return LovableOpinionOutcome.objects.create(
            matter=matter,
            source_id=uuid.uuid4(),
            outcome=OpinionOutcome.SENT,
            sent_on=sent_on,
            run=run,
            source_snapshot_sha256="0" * 64,
            recorded_at=at + dt.timedelta(minutes=LovableOpinionOutcome.objects.count()),
        )

    expected: list[tuple[date, Any]] = []

    # A — two opinions on one Teema: one at 00:30 on 1 January in Tallinn (the
    # previous year in UTC), one today.
    a = factories.MatterFactory(owner=sender, title="R101 A kaks arvamust", reference_year=2026)
    send(a, _local(year_start, 0, 30), by=sender, title="A esimene")
    send(a, _local(today, 10), by=sender, title="A teine")
    expected += [(year_start, sender), (today, sender)]

    # B — a request a person ended as answered, with no document.
    b = factories.MatterFactory(owner=sender, title="R101 B vastatud", reference_year=2026)
    MatterResponseDeadline.objects.create(
        matter=b,
        deadline=today,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        note="Vastasime e-kirjaga.",
        ended_at=_local(today, 12),
        ended_by=sender,
    )
    expected.append((today, sender))

    # C — known only from the register's imported «välja saadetud».
    c = factories.MatterFactory(owner=colleague, title="R101 C register", reference_year=2026)
    imported(c, today)
    expected.append((today, colleague))  # names nobody: the owner on the day

    # D — a Postipoiss letter and the register's statement of the same act,
    # three days apart: one opinion (docs/adr/0216 §5).
    d = factories.MatterFactory(owner=sender, title="R101 D Postipoiss", reference_year=2026)
    send(d, _local(today, 9), channel="Postipoiss", title="D kiri")
    imported(d, today - timedelta(days=3))
    expected.append((today, sender))  # no sender recorded: the owner on the day

    # E — sent by the sender, then handed to a colleague.
    e = factories.MatterFactory(owner=sender, title="R101 E üle antud", reference_year=2026)
    e_day = max(year_start, today - timedelta(days=40))
    send(e, _local(e_day, 12), by=sender, title="E arvamus")
    assign_matter(matter=e, owner=colleague, actor=department_head)
    expected.append((e_day, sender))

    # F — 23:30 on 31 December last year in Tallinn: last year's, not this year's.
    f = factories.MatterFactory(owner=sender, title="R101 F eelmine aasta", reference_year=2025)
    last_year_end = date(today.year - 1, 12, 31)
    send(f, _local(last_year_end, 23, 30), by=sender, title="F arvamus")
    expected.append((last_year_end, sender))

    return World(
        today=today,
        head=department_head,
        sender=sender,
        colleague=colleague,
        teemad=[a, b, c, d, e, f],
        expected=expected,
        handed_over=e,
    )


def _expected(world: World, start: date, end: date, person: Any = None) -> int:
    return sum(
        1
        for day, who in world.expected
        if start <= day <= end and (person is None or who.pk == person.pk)
    )


def _csv_rows(response) -> list[list[str]]:
    content = b"".join(response.streaming_content).decode("utf-8-sig")
    return list(csv.reader(io.StringIO(content), delimiter=";"))[1:]


def test_every_surface_counts_the_same_sent_opinions(client, world, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    today, head = world.today, world.head
    year_start = date(today.year, 1, 1)
    week_start = wi.start_of_iso_week(today)
    year = _expected(world, year_start, today)
    week = _expected(world, week_start, today)
    # The fixture is what it claims to be: five opinions this year (the merged
    # pair is one), last year's apart.
    assert year == 6
    assert _expected(world, date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)) == 1

    week_range = {
        dd.PERIOD_PARAM: dd.PERIOD_CUSTOM,
        dd.PERIOD_START_PARAM: week_start.strftime("%d.%m.%Y"),
        dd.PERIOD_END_PARAM: today.strftime("%d.%m.%Y"),
    }
    year_range = {dd.PERIOD_PARAM: dd.PERIOD_YEAR}

    # Osakond: the strip, Tehtud and Aruandlus.
    strip = {figure.key: figure.value for figure in dd.seis_figures(head, today)}
    assert strip["sent"] == week
    week_page = dep.build_department(head, is_head=True, today=today, params=week_range)
    assert week_page.digest.sent == week
    year_page = dep.build_department(head, is_head=True, today=today, params=year_range)
    assert year_page.digest.sent == year
    aruandlus = {row.label: row.count for row in year_page.reporting}["Saadetud arvamusi"]
    assert aruandlus == year
    # The team table's year column, every row summed (Kokku).
    column = [key for key, *_ in dd.TEAM_COLUMNS].index("sent_year")
    kokku = next(row for row in year_page.team if row.is_total)
    assert kokku.cells[column].value == year

    # Muudatused: the KPI, the people table's total and the Tehtud digest it carries.
    for params, want in ((week_range, week), (year_range, year)):
        changes = dc.build_changes(head, params, today=today)
        kpis = {kpi.key: kpi.value for kpi in changes.kpis}
        assert kpis["sent"] == want
        assert changes.people_total.sent == want
        assert changes.outputs is not None and changes.outputs.sent == want

    # The rendered pages say the same.
    client.force_login(head)
    body = client.get(reverse("matters:department"), year_range).content.decode()
    assert f"<b>{year}</b> arvamust välja" in body

    # Statistika: the figure and the list behind it.
    stats = {"periood": "aasta", "aasta": str(today.year)}
    dashboard = client.get(reverse("reporting:dashboard"), stats)
    assert dashboard.context["summary"].sent == year
    listing = client.get(
        reverse("reporting:opinion_rows"),
        {"periood": "vali", "alates": year_start.isoformat(), "kuni": today.isoformat()},
    )
    assert len(listing.context["rows"]) == year
    # The list names neither archive (owner, 28.12.2026); the CSV below still does.
    shown = listing.content.decode()
    assert opinions.POSTIPOISS_LABEL not in shown
    assert opinions.SOURCE_LABELS[opinions.SOURCE_IMPORTED] not in shown
    assert opinions.SOURCE_LABELS[opinions.SOURCE_SUBMISSION] in shown

    # Tegevus's CSV lists what its «Saadetud arvamusi» card counts.
    exported = client.get(
        reverse("reporting:export", kwargs={"slug": "saadetud-arvamused"}),
        {"periood": str(today.year)},
    )
    assert exported.status_code == 200
    rows = _csv_rows(exported)
    assert len(rows) == year
    # World D's letter is a Postipoiss letter, which since r104 (owner decision J-05,
    # FUNB-02 remainder) is named for what it is; the registered-in-Juristid label
    # stays for A, E and F.
    assert {row[-1] for row in rows} == {
        *opinions.SOURCE_LABELS.values(),
        opinions.POSTIPOISS_LABEL,
    }

    # Minu statistika, for each person: what that person is credited with.
    for person in (world.sender, world.colleague):
        data = ms.load_series(person, today, year_start, today)
        sent = data.series["saadetud"]
        assert len(sent.within(dd.Period(dd.PERIOD_YEAR, year_start, today))) == _expected(
            world, year_start, today, person
        )

    # The report builder proposes every one of them (DATA-02): the registered
    # sends, the imported statement and the answered request.
    events = rb.collect(head, year_start, today)
    proposed = [event for found in events.values() for event in found.events]
    assert len(proposed) == year
    assert {event.ref.type for event in proposed} == {
        rb.EventType.SUBMISSION,
        rb.EventType.IMPORTED,
        rb.EventType.ANSWERED,
    }

    # The MCP Teema snapshot counts the same facts, Teema by Teema (CODE-03).
    snapshots = [readers.matter_snapshot(head, str(teema.pk))["counts"] for teema in world.teemad]
    assert sum(counts["opinions_sent"] for counts in snapshots) == len(world.expected)
    by_source = [counts["opinions_sent_by_source"] for counts in snapshots]
    assert sum(item["imported_register"] for item in by_source) == 1
    assert sum(item["answered_without_document"] for item in by_source) == 1


def test_each_opinion_is_credited_by_the_rule_its_surface_states(world):
    today, head = world.today, world.head
    year_start = date(today.year, 1, 1)
    facts = opinions.opinion_facts(head)
    handed = next(fact for fact in facts if fact.matter.matter_id == world.handed_over.pk)

    # Minu statistika: the sender, though the Teema is a colleague's now (ADR 0223 §2).
    data = ms.load_series(world.sender, today, year_start, today)
    assert ms.credit_opinion(handed, data.ownership) == str(world.sender.pk)
    assert handed.actor_id == world.sender.pk
    # A statement that names nobody is the owner's on the day.
    imported = next(fact for fact in facts if fact.source == opinions.SOURCE_IMPORTED)
    assert ms.credit_opinion(imported, data.ownership) == str(world.colleague.pk)

    # Osakond's team table and the Minu asjad foldout: the Teema's current
    # owner (ADR 0214 §4, ADR 0223 §1 and §9) — the open owner question J-04.
    column = [key for key, *_ in dd.TEAM_COLUMNS].index("sent_year")
    team = {row.key: row.cells[column].value for row in dd.team_rows(head, today)}
    by_owner_now = {
        world.sender.pk: _expected(world, year_start, today, world.sender) - 1,
        world.colleague.pk: _expected(world, year_start, today, world.colleague) + 1,
    }
    for person, want in by_owner_now.items():
        assert team[str(person)] == want
    foldout = build_my_work(world.sender, today).stats
    assert foldout is not None
    year_sent = {row.label: row.value for row in foldout.year}["arvamusi välja"]
    assert year_sent == by_owner_now[world.sender.pk]


def test_tehtud_counts_the_opinions_its_rows_cannot_list(world):
    """The rows stay the registered documents (ADR 0214 §6); the number is every opinion."""
    today, head = world.today, world.head
    period = dd.Period(dd.PERIOD_YEAR, date(today.year, 1, 1), today)
    digest = dd.build_digest(head, period, dd.KIND_ALL)
    sent_rows = [row for row in digest.rows if row.kind == "sent"]
    assert digest.sent == _expected(world, period.start, period.end)
    # A, A, D and E are documents; B (answered) and C (imported) are not.
    assert len(sent_rows) == 4


@pytest.fixture
def builds(monkeypatch):
    """How many times the department-wide facts are built during one request."""
    calls = {"opinion_facts": 0, "matter_facts": 0}
    real_facts, real_matters = opinions.opinion_facts, opinions.matter_facts

    def counted_facts(*args, **kwargs):
        calls["opinion_facts"] += 1
        return real_facts(*args, **kwargs)

    def counted_matters(*args, **kwargs):
        calls["matter_facts"] += 1
        return real_matters(*args, **kwargs)

    monkeypatch.setattr(opinions, "opinion_facts", counted_facts)
    monkeypatch.setattr(opinions, "matter_facts", counted_matters)
    return calls


@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("matters:department", {dd.PERIOD_PARAM: dd.PERIOD_YEAR}),
        ("matters:department_changes", {dd.PERIOD_PARAM: dd.PERIOD_YEAR}),
        ("matters:my_work", {}),
        ("matters:my_statistics", {}),
        ("matters:my_week_records", {"naitaja": "saadetud"}),
        ("reporting:dashboard", {}),
        ("reporting:opinion_rows", {}),
        ("reporting:overview", {}),
        ("reporting:activity", {}),
    ],
)
def test_the_sent_opinions_are_built_once_per_request(client, world, builds, url, params):
    client.force_login(world.head)
    response = client.get(reverse(url), params)
    assert response.status_code == 200
    assert builds["opinion_facts"] == 1, builds
    assert builds["matter_facts"] <= 1, builds

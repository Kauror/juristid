"""r103 acceptance: a TEST («Testandmed») native Teema and everything done on it stay out of
official reporting and out of every outbound path (docs/adr/0024, 0241 §5).

The method is a **before/after** on one invented department: every reporting
surface is read with only REAL work in it, then a TEST native Teema is added and
given the same derived activity a real one has — a sent Koja arvamus, a meeting,
a consultation round, a dated step, an opinion deadline, a closure — and every
surface is read again and must be identical. Then the same record is reclassified
REAL and the surfaces must change: that proves each surface would have shown the
record, so «identical» is not a surface that shows nothing at all.

What is deliberately *not* narrowed (ADR 0024 «no operational queryset filters
TEST out»; ADR 0159, Muudatused is a log of acts): the register (its «Andmeklass»
filter defaults to Kõik), Minu asjad's work lists, Osakond's work lists, Muudatused,
and the in-app notifications. Those are operational, and a tester must be able to
work a TEST Teema; that half is asserted here too, so a later change to either rule
is a visible decision. Completed-work figures — Osakond «Tehtud» and the Minu asjad
statistics foldout — are real-only throughout since r109 (TQ-A-08).
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun, SyncMode
from app.matters.closure_services import close_matter
from app.matters.enums import MatterDataClass
from app.matters.matter_create_services import create_matter, set_matter_data_class
from app.matters.models import Matter, MatterReferenceSequence
from app.workflow.enums import Disposition
from tests import factories
from tests.follow_ups import day, send_koja_arvamus

pytestmark = pytest.mark.django_db

TEST_TITLE = "Testandmete arvamusteema"
REAL_TITLE = "Päris arvamusteema"

#: Statistika pages and exports (`reporting:` namespace) and the register's
#: «kõikide andmetega» workbook. Each is a published or exported figure.
REPORTING_URLS = [
    ("reporting:dashboard", {}),
    ("reporting:opinion_rows", {}),
    ("reporting:matters", {}),
    ("reporting:activity", {}),
    ("reporting:submissions", {}),
    ("reporting:export", {"slug": "teemad"}),
    ("reporting:export", {"slug": "arvamused"}),
    ("reporting:export", {"slug": "saadetud-arvamused"}),
]

_VOLATILE = [
    re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"'),
    re.compile(r'nonce="[^"]+"'),
    re.compile(r'"csrfToken":\s*"[^"]+"'),
    re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\b"),  # «uuendatud 09:41»
]


def _normalise(text: str) -> str:
    for pattern in _VOLATILE:
        text = pattern.sub("", text)
    return text


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _read(client: Client, name: str, kwargs: dict[str, str]) -> str:
    response = client.get(reverse(name, kwargs=kwargs or None))
    assert response.status_code == 200, (name, kwargs, response.status_code)
    content = (
        b"".join(response.streaming_content)  # type: ignore[attr-defined]
        if response.streaming
        else response.content
    )
    return _normalise(unescape(content.decode("utf-8-sig", errors="replace")))


def _activity(matter: Matter, owner: Any, ministry: Any) -> None:
    from app.matters import workspace
    from app.matters.response_deadlines import change_response_deadline
    from app.workflow.services import set_next_action_for_new_work

    change_response_deadline(matter=matter, deadline=day(-1), actor=owner)
    # The export opens on this year, so on 1 and 2 January the send is not two days back.
    sent_on = max(day(-2), day(0).replace(month=1, day=1))
    send_koja_arvamus(matter, owner, [ministry], sent_on)
    workspace.add_matter_meeting(
        matter=matter, author=owner, summary="Kohtumine ministeeriumiga", occurred_on=day(-3)
    )
    workspace.add_matter_engagement(
        matter=matter, author=owner, audience="Liikmed", occurred_on=day(-4)
    )
    set_next_action_for_new_work(
        matter=matter, text="Järelkontroll", target_date=day(2), actor=owner
    )


@pytest.fixture
def world():
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    MatterReferenceSequence.objects.update_or_create(year=2026, defaults={"last_number": 240})
    LovableSyncRun.objects.create(
        run_key="2026-11-29",
        trigger="SCHEDULED",
        mode=SyncMode.APPLY,
        started_at=timezone.now(),
        mapping_version="test",
    )
    head = factories.DepartmentHeadFactory(display_name="Olev Osakonnajuhataja")
    owner = factories.UserFactory(display_name="Sandra Spetsialist")
    ministry = factories.OrganisationFactory(name="Sünteetiline Ministeerium")
    real = create_matter(title=REAL_TITLE, actor=owner, owner=owner, reference_year=2026)
    _activity(real, owner, ministry)
    return {"head": head, "owner": owner, "ministry": ministry, "real": real}


def _add_test_record(world: dict[str, Any]) -> Matter:
    owner = world["owner"]
    test = create_matter(
        title=TEST_TITLE,
        actor=world["head"],
        owner=owner,
        reference_year=2026,
        data_class=MatterDataClass.TEST,
    )
    assert test.display_reference.startswith("J-") and test.is_test_data
    _activity(test, owner, world["ministry"])
    return test


def _reporting(world: dict[str, Any]) -> dict[str, str]:
    head = _client(world["head"])
    surfaces = {f"{name}{kwargs}": _read(head, name, kwargs) for name, kwargs in REPORTING_URLS}
    surfaces["matters:export_full"] = _workbook_text(head, "matters:export_full")
    surfaces["reporting:export_legacy_xlsx"] = _workbook_text(head, "reporting:export_legacy_xlsx")
    surfaces["matters:my_statistics"] = _read(_client(world["owner"]), "matters:my_statistics", {})
    return surfaces


def _workbook_text(client: Client, name: str, stamps_seen: list[str] | None = None) -> str:
    from io import BytesIO

    from openpyxl import load_workbook

    response = client.get(reverse(name))
    assert response.status_code == 200, name
    book = load_workbook(
        BytesIO(b"".join(response.streaming_content) if response.streaming else response.content)
    )  # PERF-11: streamed
    text = "\n".join(
        "|".join("" if c.value is None else str(c.value) for c in row)
        for sheet in book.worksheets
        for row in sheet.iter_rows()
    )
    # The file says when it was made — «Koostatud 3. detsember 2026 13:15, koostaja …»
    # (Teemad export) or «Koostatud: 03.12.2026 13:15 (Eesti aeg)» (old-format
    # workbook). Two reads a minute (or a midnight) apart must not look like a TEST
    # record leaking into it. Only that generated-at stamp is dropped, exactly once
    # per file — every record date and value is still compared. (r106 FULL run
    # 46607682375 attempt 1 failed on the old-format stamp: «10:40» vs «10:41».)
    if stamps_seen is not None:
        stamps_seen.extend(match.group(0) for match in _GENERATED_AT.finditer(text))
    text, stamps = _GENERATED_AT.subn(r"\g<1><koostamise aeg>", text)
    assert stamps == 1, (name, stamps)
    return text


_GENERATED_AT = re.compile(
    r"(Koostatud:? )(?:\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}(?= \(Eesti aeg\))"
    r"|[^\n|,]*? \d{1,2}:\d{2}(?=, koostaja))"
)


def _figures(world: dict[str, Any]) -> dict[str, Any]:
    """The reporting populations as data: opinion_facts, Osakond's sent counts, the
    report builder's readable Teemad, the register-year groups."""
    from app.matters.department_dashboard import _sent_by_owner, sent_submissions
    from app.reporting import opinions
    from app.reporting.report_builder.sources import readable_matters

    head = world["head"]
    facts = opinions.opinion_facts(head)
    return {
        "opinion_facts": sorted(str(f.matter.matter_id) for f in facts),
        "osakond_sent_by_owner": {
            str(k): v for k, v in _sent_by_owner(head, since=day(-30), until=day(0)).items()
        },
        "report_builder": sorted(
            str(pk) for pk in readable_matters(head).values_list("pk", flat=True)
        ),
        # Osakond «Tehtud» counts completed work: real data only (r103 PK-01, TQ-A-08).
        "osakond_tehtud_sent": sent_submissions(head, since=day(-30), until=day(0)).count(),
    }


def test_test_records_and_their_activity_never_enter_official_reporting(world):
    before_pages = _reporting(world)
    before = _figures(world)
    assert REAL_TITLE in before_pages["reporting:opinion_rows{}"]

    test = _add_test_record(world)
    after_pages = _reporting(world)
    after = _figures(world)

    for surface, text in after_pages.items():
        assert TEST_TITLE not in text, surface
        assert test.display_reference not in text, surface
        assert text == before_pages[surface], surface
    assert after["opinion_facts"] == before["opinion_facts"]
    assert after["osakond_sent_by_owner"] == before["osakond_sent_by_owner"]
    assert after["report_builder"] == before["report_builder"]
    # Osakond «Tehtud» is a digest of counts, so it reads real data only: its rows
    # now agree with its «arvamust välja» figure (audit r99 CODE-02, r103 PK-01;
    # ADR 0214 §6, ADR 0024 «reporting must opt in»). Until r102 it listed TEST.
    assert after["osakond_tehtud_sent"] == before["osakond_tehtud_sent"]

    # Sensitivity: the same record as REAL changes the very same surfaces.
    set_matter_data_class(matter=test, data_class=MatterDataClass.REAL, actor=world["head"])
    real_pages = _reporting(world)
    real = _figures(world)
    assert str(test.pk) in real["opinion_facts"]
    assert real["osakond_sent_by_owner"] != before["osakond_sent_by_owner"]
    changed = {s for s, text in real_pages.items() if text != before_pages[s]}
    assert {
        "reporting:opinion_rows{}",
        "reporting:export{'slug': 'saadetud-arvamused'}",
        "matters:export_full",
        "matters:my_statistics",
    } <= changed


def test_a_workbook_read_a_minute_or_a_midnight_later_compares_equal(world, monkeypatch):
    """The comparison above must not depend on the wall clock: both workbooks read
    at 23:59 and again at 00:00 the next day (Tallinn) normalise to the same text,
    while the raw stamps did differ and a real record change still shows."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    clock = {"now": datetime(2026, 12, 3, 23, 59, 30, tzinfo=ZoneInfo("Europe/Tallinn"))}
    # Django's own clock: every timezone.now() / localtime() / localdate() the
    # exports make reads the same frozen instant.
    monkeypatch.setattr(timezone, "now", lambda: clock["now"])
    head = _client(world["head"])

    for name in ("matters:export_full", "reporting:export_legacy_xlsx"):
        clock["now"] = datetime(2026, 12, 3, 23, 59, 30, tzinfo=ZoneInfo("Europe/Tallinn"))
        seen: list[str] = []
        first = _workbook_text(head, name, seen)
        clock["now"] += timedelta(minutes=1)
        second = _workbook_text(head, name, seen)
        # The frozen clock reached the stamp, and the two reads straddle midnight.
        assert len(seen) == 2 and "23:59" in seen[0] and "00:00" in seen[1], (name, seen)
        assert first == second, name

    # The negative control: the same read after a real change is NOT equal.
    before = _workbook_text(head, "matters:export_full")
    Matter.objects.filter(pk=world["real"].pk).update(title="Muudetud pealkiri")
    assert _workbook_text(head, "matters:export_full") != before


def test_a_closed_test_record_moves_no_closure_figure(world):
    from app.reporting import opinions

    test = _add_test_record(world)
    before = _reporting(world)
    close_matter(
        matter=test,
        disposition=Disposition.COMPLETED,
        actor=world["head"],
        follow_ups_confirmed=True,
    )
    after = _reporting(world)
    for surface, text in after.items():
        assert text == before[surface], surface
    assert test.pk not in {f.matter.matter_id for f in opinions.opinion_facts(world["head"])}


def test_osakond_aruandlus_rail_counts_no_test_record(world):
    """TQ-A-02: Osakond «Aruandlus <aasta>» is a reporting block. «Saadetud
    arvamusi» in it was real data only while «Suletud teemasid» and «Teemasid
    töövõiduga» counted the register's default, real and TEST together — the
    disagreement Statistika's copy of the same rows had and lost
    (`overview_strip._scoped`). Each row's link opens the list it counted."""
    from urllib.parse import parse_qs, urlparse

    from app.matters import department_dashboard as dd

    def rail() -> dict[str, tuple[int, str]]:
        return {row.label: (row.count, row.url) for row in dd.reporting_rail(world["head"])}

    test = _add_test_record(world)
    before = rail()
    close_matter(
        matter=test,
        disposition=Disposition.COMPLETED,
        actor=world["head"],
        follow_ups_confirmed=True,
    )
    after = rail()
    assert after == before
    for label in ("Suletud teemasid", "Teemasid töövõiduga"):
        assert parse_qs(urlparse(after[label][1]).query)["andmed"] == ["paris"], label

    # Sensitivity: the same closed record as REAL is counted.
    set_matter_data_class(matter=test, data_class=MatterDataClass.REAL, actor=world["head"])
    assert rail()["Suletud teemasid"][0] == before["Suletud teemasid"][0] + 1


def test_test_records_are_still_operational_work(world):
    """The deliberate other half: a tester can find and work a TEST Teema."""
    from app.notifications import deadlines
    from app.notifications.models import DeadlineNotification

    test = _add_test_record(world)
    owner, head = world["owner"], world["head"]
    assert TEST_TITLE in unescape(_client(owner).get(reverse("matters:my_work")).content.decode())
    register = _client(head)

    def table(**params: str) -> str:
        page = unescape(register.get(reverse("matters:matter_list"), params).content.decode())
        return page[page.index('<table class="table table--register') :].split("</table>", 1)[0]

    everything, only_test, only_real = table(), table(andmed="test"), table(andmed="paris")
    assert TEST_TITLE in everything and REAL_TITLE in everything
    assert TEST_TITLE in only_test and REAL_TITLE not in only_test
    assert TEST_TITLE not in only_real and REAL_TITLE in only_real
    deadlines.reconcile_deadline_notifications()
    assert DeadlineNotification.objects.filter(matter=test, recipient=owner).exists()


def test_nothing_about_a_test_record_leaves_the_system(world, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.invalid"
    from app.mcp_server.readers import list_matters
    from app.notifications.email import deliver_email
    from app.register_watch import candidates_ai, outbound

    test = _add_test_record(world)
    real = world["real"]

    # Register-watch AI: never offered, never sent.
    assert not outbound.may_send(test) and outbound.may_send(real)
    assert test not in outbound.sendable_topics() and real in outbound.sendable_topics()
    assert str(test.pk) not in candidates_ai.open_topics()
    # Notifications: e-mail delivery is not built and refuses even where allowed.
    settings.AUTH_MODE = "local_password"
    settings.NOTIFICATION_EMAIL_ENABLED = True
    assert deliver_email(world["owner"], object()) is False
    # MCP reads: real only unless the client asks, and then labelled.
    default = list_matters(world["head"], responsible=None)
    assert TEST_TITLE not in str(default)
    widened = list_matters(world["head"], include_test_data=True)
    assert f"[TEST] {TEST_TITLE}" in str(widened) or f"[TEST] {test.display_reference}" in str(
        widened
    )


def test_mcp_create_never_makes_test_data_even_for_the_head(world):
    from pydantic import ValidationError

    from app.mcp_writes.operations import get
    from tests.test_mcp_write_operations_support import commit, prepare

    head = world["head"]
    executed = commit("create_matter", head, prepare("create_matter", head, title="MCP päris"))
    assert Matter.objects.get(pk=executed.record_id).data_class == MatterDataClass.REAL
    # The closed argument model has no data class to ask for.
    operation = get("create_matter")
    assert operation is not None
    with pytest.raises(ValidationError, match="data_class"):
        operation.arguments.model_validate({"title": "MCP test", "data_class": "TEST"})


def test_minu_statistika_counts_no_test_activity(world):
    """Sissekanded, Lõpetatud teemad, «uued» and the coverage marker read real Teemad only
    (docs/adr/0024 «every statistic starts from real_data()», 0241 §5)."""
    from app.matters.entry_services import add_entry
    from app.matters.my_statistics import (
        created_since,
        load_series,
        recording_since,
        reliable_since,
    )

    owner = world["owner"]
    before_reliable = reliable_since(owner, recording_since())
    test = _add_test_record(world)
    add_entry(matter=test, body="Märge testandmetel", author=owner)
    close_matter(
        matter=test, disposition=Disposition.COMPLETED, actor=owner, follow_ups_confirmed=True
    )

    data = load_series(owner, day(0), day(-30), day(0))
    for key, series in data.series.items():
        assert test.pk not in {record.matter_id for record in series.records}, key
    assert test.pk not in {pk for pk, _day in created_since(owner, day(-30))}
    assert reliable_since(owner, recording_since()) == before_reliable


def test_completed_work_figures_count_no_test_record(world):
    """TQ-A-08 (owner rule 4.12.2026): completed-work figures are real-only. Osakond
    «Tehtud» counted «arvamust välja» and «suletud» real-only but «töövõitu» and
    «sissekannet» real and TEST together, and so did the rows under them; the Minu
    asjad statistics foldout counted «sissekandeid» and «lõpetatud teemasid» with
    TEST. A TEST Teema with a confirmed work victory, an entry and a closure now
    moves none of those figures or rows; the same record as REAL moves each one."""
    from app.intelligence.enums import WorkVictoryStatus
    from app.matters import department_dashboard as dd
    from app.matters.my_work import person_stats

    head, owner = world["head"], world["owner"]
    period = dd.period_from({"periood": "30"}, today=timezone.localdate())

    def figures() -> tuple[Any, ...]:
        digest = dd.build_digest(head, period)
        stats = person_stats(owner, owner, timezone.localdate())
        return (
            (digest.sent, digest.closed, digest.victories, digest.entries),
            sorted((row.kind, row.text) for row in digest.rows),
            [(row.label, row.value) for row in stats.month + stats.year],
        )

    def victory(matter: Matter) -> None:
        factories.WorkVictoryFactory(
            matter=matter,
            title=f"Töövõit {matter.title}",
            status=WorkVictoryStatus.CONFIRMED,
            confirmed_at=timezone.now(),
            confirmed_by=owner,
        )

    victory(world["real"])
    factories.EntryFactory(matter=world["real"], author=owner)
    before = figures()
    assert before[0][2] == 1 and before[0][3] >= 1  # the real victory and entry count

    test = _add_test_record(world)
    victory(test)
    factories.EntryFactory(matter=test, author=owner)
    close_matter(
        matter=test,
        disposition=Disposition.COMPLETED,
        actor=owner,
        follow_ups_confirmed=True,
    )
    assert figures() == before
    assert TEST_TITLE not in str(figures()[1])

    # Sensitivity: the same record as REAL moves every completed-work figure.
    set_matter_data_class(matter=test, data_class=MatterDataClass.REAL, actor=head)
    after = figures()
    assert after[0][1] == before[0][1] + 1  # suletud
    assert after[0][2] == before[0][2] + 1  # töövõitu
    assert after[0][3] > before[0][3]  # sissekannet
    assert any(text == TEST_TITLE for _, text in after[1])
    month_before, month_after = dict(before[2][:3]), dict(after[2][:3])
    assert month_after["sissekandeid"] > month_before["sissekandeid"]
    assert month_after["lõpetatud teemasid"] == month_before["lõpetatud teemasid"] + 1

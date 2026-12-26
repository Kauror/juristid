"""Haldus says «unknown» when it could not read something, and lists what waits for a person."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts.enums import UserRole
from app.haldus import db_connections, letters_views, overview, views
from app.intelligence.services import add_work_victory_candidate
from app.notifications import feed, inbox, personal
from app.notifications.models import PersonalReminder
from app.register_watch.models import WatchRun
from app.software_updates import reading
from app.software_updates.models import WatchReading
from tests import factories
from tests.admin_session import apply_admin_gate, choose, pass_gate, technical_admin, verified
from tests.test_software_updates import DATA, NOW, _issue

pytestmark = pytest.mark.django_db


def test_a_proposed_work_victory_waits_in_haldus_with_its_two_answers(client, settings):
    apply_admin_gate(settings)
    head = factories.DepartmentHeadFactory()
    matter = factories.MatterFactory(title="Näidisteema")
    record = add_work_victory_candidate(matter=matter, title="Ettepanek võeti arvesse")
    pass_gate(client)
    choose(client, head)

    page = client.get(reverse("haldus:osakond")).content.decode()
    assert "1 ootab ülevaatust" in page and "Ettepanek võeti arvesse" in page
    confirm = reverse(
        "intelligence:confirm_work_victory", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )
    assert confirm in page
    assert client.post(confirm).status_code == 302

    page = client.get(reverse("haldus:osakond")).content.decode()
    assert "ülevaatust ootavaid ei ole" in page and "Ettepanek võeti arvesse" not in page


def test_nobody_else_is_shown_the_proposed_victories():
    add_work_victory_candidate(matter=factories.MatterFactory(), title="Ettepanek")
    lawyer = factories.UserFactory(role=UserRole.SPECIALIST)
    assert views._candidate_victories(lawyer) is None and views._shown_victories(lawyer) == []


@pytest.mark.parametrize("unread", ["_search_freshness", "_processing_errors"])
def test_the_system_line_is_unknown_when_a_part_was_not_read(monkeypatch, unread):
    monkeypatch.setattr(views, "_readiness", lambda: {"ok": True, "problems": 0})
    monkeypatch.setattr(views, "_search_freshness", lambda: {"ok": True})
    monkeypatch.setattr(views, "_processing_errors", lambda: {"extraction_failed": 0})
    assert overview._system(SimpleNamespace()).state == overview.OK
    answer = None if unread == "_search_freshness" else {"extraction_failed": None}
    monkeypatch.setattr(views, unread, lambda: answer)
    assert overview._system(SimpleNamespace()).state == overview.UNKNOWN


def test_an_empty_connection_log_is_not_a_day_without_refusals(tmp_path, settings):
    settings.JURISTID_DB_LOG_DIR = str(tmp_path)
    assert db_connections.overview().problem


def _handed_over(**data) -> None:
    stored = reading.record(
        _issue(
            "Update watch: 0 security, 0 updates (2026-12-12)", {**DATA, "packages": [], **data}
        ),
        {},
    )
    WatchReading.objects.filter(pk=stored.pk).update(read_at=NOW)


def test_a_check_that_could_not_ask_everything_is_not_called_newest():
    _handed_over()
    assert reading.signal_text(NOW)[0] == "ok"
    _handed_over(errors=["PyPI did not answer"])
    assert reading.signal_text(NOW)[0] == "unknown"


def test_a_waiting_server_image_is_in_the_list_of_updates():
    _handed_over(
        images=[
            {"image": "postgres:18", "kind": "rebuilt", "detail": "the tag moved", "where": "x"},
            {"image": "postgres:18", "kind": "newer tag", "detail": "19", "where": "x"},
        ]
    )
    [row] = reading.overview(NOW).updates
    assert (row["package"], row["current"], row["newest"]) == ("postgres:18", "18", "19")


def test_the_letters_keep_a_search_for_one_and_survive_a_typed_superscript():
    chosen = letters_views._filters({"q": "1", "lk": "²", "aasta": "²"})
    assert (chosen["q"], chosen["lk"], chosen["aasta"]) == ("1", "1", "")
    assert "q=1" in letters_views._query(chosen, lk="2")
    assert "lk=" not in letters_views._query(chosen)


def test_a_typed_superscript_reference_is_only_not_found(client, settings, monkeypatch):
    from app.legacy_import import lovable_closure_hold

    apply_admin_gate(settings)
    monkeypatch.setattr(lovable_closure_hold, "sync_writes", lambda: True)
    admin, secret = technical_admin()
    verified(client, admin, secret)
    url = reverse("haldus:data_sync_release_hold")
    assert client.get(url, {"viide": "²_1"}).status_code == 302


def test_a_refused_check_says_so_on_the_lovable_page(client, settings, monkeypatch):
    from app.audit.models import SecurityAuditEvent
    from app.legacy_import import lovable_sync

    apply_admin_gate(settings)
    admin, secret = technical_admin()
    verified(client, admin, secret)

    def _refuse(**_: object) -> None:
        raise lovable_sync.SyncRefused("COHORT_MISSING", "no cohort")

    monkeypatch.setattr(lovable_sync, "run_sync", _refuse)
    before = SecurityAuditEvent.objects.count()
    answer = client.post(reverse("haldus:lovable_check"), follow=True)
    assert [str(m) for m in answer.context["messages"]]
    assert SecurityAuditEvent.objects.count() == before + 1


def test_a_killed_run_does_not_list_what_the_next_one_found(client):
    from app.haldus import register_watch_views
    from app.register_watch.models import WatchFinding

    start = timezone.now() - dt.timedelta(days=2)
    killed = WatchRun.objects.create(started_at=start)
    WatchRun.objects.create(
        started_at=start + dt.timedelta(days=1), finished_at=start + dt.timedelta(days=1, hours=1)
    )
    asked = []
    original = WatchFinding.objects.filter

    def _filter(*args, **kwargs):
        asked.append(args)
        return original(*args, **kwargs)

    client.force_login(factories.UserFactory(role=UserRole.SPECIALIST))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(register_watch_views.WatchFinding.objects, "filter", _filter)
        page = client.get(reverse("haldus:register_watch_run", args=[killed.pk]))
    assert page.status_code == 200
    assert "created_at__lt" in str(asked[0][0])


def test_an_own_reminder_on_a_closed_teema_is_not_offered_back(specialist):
    today = timezone.localdate()
    matter = factories.MatterFactory(owner=specialist)
    row = PersonalReminder.objects.create(recipient=specialist, matter=matter, remind_on=today)
    personal.mark_read(row)
    row = personal.own_row(specialist, row.pk)
    [item] = feed._personal_items([row], today)
    assert item.can_unread and item.state == inbox.STATE_READ
    row.matter.is_open = False
    [item] = feed._personal_items([row], today)
    assert not item.can_unread


def test_the_nightly_sync_is_deliberately_off_on_a_test_instance(settings):
    from app.core import nightly_outcome
    from app.legacy_import import lovable_sync
    from app.legacy_import.lovable_sync_models import SyncMode

    lovable_sync.set_mode(SyncMode.COMPARE, reason="t")
    since = timezone.now() - dt.timedelta(hours=1)
    night = nightly_outcome.classify("lovable", since=since, rc=0)
    assert night.outcome == nightly_outcome.SKIPPED_UNEXPECTED
    settings.JURISTID_INSTANCE_ROLE = "test"
    night = nightly_outcome.classify("lovable", since=since, rc=0)
    assert night.outcome == nightly_outcome.SKIPPED_DELIBERATE

"""The nightly ``maintenance`` step (audit A-05): retention with no page visit, no false PASS.

Held here: the MCP call log loses exactly the rows past 90 days (one second either side of the
cutoff), expired sessions go and live ones stay, a second run deletes nothing, a part that fails
makes the step FAILED while the other part still runs, the outcome is classified from the
command's own line, and opening the Haldus page deletes nothing.
"""

from __future__ import annotations

import datetime as dt
import io
import json
from typing import Any

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.core import nightly_outcome
from app.core.management.commands import nightly_maintenance
from app.mcp_writes import call_log
from app.mcp_writes.models import McpToolCall
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

NOW = dt.datetime(2026, 12, 10, 1, 0, tzinfo=dt.UTC)
CUTOFF = NOW - dt.timedelta(days=call_log.RETENTION_DAYS)


def _call(at: dt.datetime) -> McpToolCall:
    row = McpToolCall.objects.create(tool="search", outcome="ok")
    McpToolCall.objects.filter(pk=row.pk).update(created_at=at)
    return row


def _session(expires: dt.datetime) -> str:
    store = SessionStore()
    store["x"] = 1
    store.create()
    Session.objects.filter(session_key=store.session_key).update(expire_date=expires)
    return str(store.session_key)


def _outcome_line(out: str) -> dict:
    line = next(x for x in out.splitlines() if x.startswith(nightly_maintenance.OUTCOME_PREFIX))
    return json.loads(line.removeprefix(nightly_maintenance.OUTCOME_PREFIX))


def test_the_cutoff_keeps_the_last_second_of_retention_and_deletes_the_one_before():
    gone = _call(CUTOFF - dt.timedelta(seconds=1))
    kept_at = _call(CUTOFF)
    kept_after = _call(CUTOFF + dt.timedelta(seconds=1))
    expired = _session(NOW - dt.timedelta(seconds=1))
    live = _session(NOW + dt.timedelta(days=1))

    counts = nightly_maintenance.run(now=NOW)

    assert counts == {
        "dry_run": False,
        "failed": [],
        "skipped": ["lovable_parity"],
        "unread": [],
        "mcp_calls_deleted": 1,
        "sessions_deleted": 1,
        "failures_deleted": 0,
        "connections_deleted": 0,
        "sign_ins_deleted": 0,
        "pictures_deleted": 0,
        "save_marks_deleted": 0,
        "lovable_parity_recorded": 0,  # no stored Lovable reading in this test
        "koda_news_suggested": 0,  # switched off
        "koda_overviews_suggested": 0,
        "status": "ok",
    }
    assert set(McpToolCall.objects.values_list("pk", flat=True)) == {kept_at.pk, kept_after.pk}
    assert not McpToolCall.objects.filter(pk=gone.pk).exists()
    assert set(Session.objects.values_list("session_key", flat=True)) == {live}
    assert expired != live

    again = nightly_maintenance.run(now=NOW)
    assert again["mcp_calls_deleted"] == 0 and again["sessions_deleted"] == 0


def test_a_dry_run_counts_and_deletes_nothing():
    _call(CUTOFF - dt.timedelta(days=1))
    _session(NOW - dt.timedelta(days=1))

    counts = nightly_maintenance.run(dry_run=True, now=NOW)

    assert counts["mcp_calls_deleted"] == 1 and counts["sessions_deleted"] == 1
    assert McpToolCall.objects.count() == 1 and Session.objects.count() == 1


def test_the_command_ends_with_its_machine_line_and_succeeds():
    _call(timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS + 1))
    out = io.StringIO()

    call_command("nightly_maintenance", "--outcome-json", stdout=out)

    reported = _outcome_line(out.getvalue())
    assert reported["status"] == "ok" and reported["mcp_calls_deleted"] == 1
    verdict = nightly_outcome.classify("maintenance", since=NOW, rc=0, reported=reported)
    assert verdict.outcome == nightly_outcome.SUCCEEDED
    assert verdict.counts == {
        "mcp_calls_deleted": 1,
        "sessions_deleted": 0,
        "failures_deleted": 0,
        "connections_deleted": 0,
        "sign_ins_deleted": 0,
        "pictures_deleted": 0,
        "save_marks_deleted": 0,
        "lovable_parity_recorded": 0,
        "koda_news_suggested": 0,
        "koda_overviews_suggested": 0,
    }


def test_a_failing_part_fails_the_step_and_the_other_part_still_runs(monkeypatch):
    def broken(**_: object) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(
        nightly_maintenance,
        "PARTS",
        (
            ("mcp_calls_deleted", broken),
            ("sessions_deleted", nightly_maintenance.clear_expired_sessions),
        ),
    )
    _session(timezone.now() - dt.timedelta(days=1))
    out, err = io.StringIO(), io.StringIO()

    with pytest.raises(SystemExit) as stopped:
        call_command("nightly_maintenance", "--outcome-json", stdout=out, stderr=err)

    assert stopped.value.code == 1
    assert Session.objects.count() == 0, "the sessions part ran although the first failed"
    reported = _outcome_line(out.getvalue())
    assert reported["failed"] == ["mcp_calls"] and reported["status"] == "failed"
    assert "boom" not in out.getvalue() + err.getvalue()
    verdict = nightly_outcome.classify("maintenance", since=NOW, rc=1, reported=reported)
    assert verdict.outcome == nightly_outcome.FAILED and "mcp_calls" in verdict.reason


@pytest.mark.parametrize(
    ("rc", "reported", "expected"),
    [
        (0, None, nightly_outcome.FAILED),
        (124, None, nightly_outcome.FAILED),
        (1, {"status": "ok", "failed": []}, nightly_outcome.FAILED),
        (0, {"status": "weird", "failed": []}, nightly_outcome.FAILED),
        (
            0,
            {"status": "ok", "failed": [], "mcp_calls_deleted": 0},
            nightly_outcome.SUCCEEDED_NO_NEW,
        ),
    ],
)
def test_the_verdict_is_never_a_success_it_cannot_show(rc, reported, expected):
    assert nightly_outcome.classify("maintenance", since=NOW, rc=rc, reported=reported).outcome == (
        expected
    )


def _maintenance_ran() -> None:
    from app.core.models import NightlyStepRecord

    NightlyStepRecord.objects.create(
        cycle_start=timezone.now() - dt.timedelta(days=1),
        step="maintenance",
        outcome="SUCCEEDED",
        recorded_at=timezone.now(),
    )


def test_opening_the_haldus_page_deletes_nothing(client, settings):
    apply_admin_gate(settings)
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    _maintenance_ran()
    old = _call(timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS + 5))

    page = client.get(reverse("haldus:mcp_calls") + "?periood=all")

    assert page.status_code == 200
    assert McpToolCall.objects.filter(pk=old.pk).exists()
    assert "igaöises hoolduses" in page.content.decode()


def test_the_step_is_scheduled_like_every_bounded_step():
    from app.core import nightly_schedule

    assert "maintenance" in nightly_outcome.STEPS and "maintenance" in nightly_outcome.NEW_STEPS
    assert nightly_schedule.EXECUTION_BUDGET["maintenance"] == dt.timedelta(minutes=8)
    assert nightly_schedule.FINISH_BY["maintenance"] <= nightly_schedule.CYCLE_COMPLETE_BY


def test_until_the_step_has_run_once_the_page_still_purges(client, settings):
    """Review of A-05: a release without the new host script must not stop the retention."""
    apply_admin_gate(settings)
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    old = _call(timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS + 5))
    recent = _call(timezone.now() - dt.timedelta(days=1))

    assert client.get(reverse("haldus:mcp_calls")).status_code == 200

    assert not McpToolCall.objects.filter(pk=old.pk).exists()
    assert McpToolCall.objects.filter(pk=recent.pk).exists()


def test_the_missing_step_is_reported_after_its_grace_date():
    """Never run and past the grace date: the night shows `maintenance` as missing."""
    from app.core import integration_status
    from app.core.models import NightlyStepRecord

    grace = nightly_outcome.NEW_STEP_GRACE_UNTIL["maintenance"]
    assert grace <= dt.date(2027, 1, 31)  # long before the 90-day promise could break (8.3.2027)

    from app.core import nightly_schedule

    def night(day: dt.date) -> Any:
        start = nightly_schedule.cycle_start_on(day)
        NightlyStepRecord.objects.create(
            cycle_start=start, step="lovable", outcome="SUCCEEDED", recorded_at=start
        )
        later = start + dt.timedelta(hours=20)
        [found] = integration_status.history(nights=1, now=later).nights
        [step] = [s for s in found.steps if s.step == "maintenance"]
        return step

    assert night(grace).expected is False
    assert night(grace + dt.timedelta(days=1)).expected is True

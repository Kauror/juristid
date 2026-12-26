"""`get_data_freshness`: how current the data is (docs/adr/0243 §5).

The state comes from `integration_status.sources()`, the Haldus page's own function, so the two
cannot disagree. What is held here: dates and states only, no operational detail, no waiting counts,
and unknown is never read as fresh.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from app.mcp_server import readers
from app.mcp_server.readers import NotFound
from app.register_watch.models import (
    CandidateStatus,
    SweepRun,
    TopicCandidate,
    WatchRun,
)

pytestmark = pytest.mark.django_db


def _by_source(answer):
    return {row["source"]: row for row in answer["sources"]}


def test_the_sources_are_the_tools_own_and_not_the_hosts_or_the_agendas(specialist):
    rows = _by_source(readers.data_freshness(specialist))

    assert {"lovable", "register-watch", "register-sweep"} <= set(rows)
    assert "backup" not in rows
    assert "government-agenda" not in rows


def test_a_source_with_no_record_is_unknown_and_listed_as_needing_attention(specialist):
    answer = readers.data_freshness(specialist)
    rows = _by_source(answer)

    assert rows["lovable"]["state"] == "unknown"
    assert rows["lovable"]["last_success_at"] is None
    assert "lovable" in answer["needs_attention"]


def test_a_recent_error_free_run_reads_fresh_and_a_partial_one_does_not(specialist, settings):
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    now = timezone.now()
    SweepRun.objects.create(
        started_at=now - timedelta(hours=2), finished_at=now - timedelta(hours=1)
    )

    rows = _by_source(readers.data_freshness(specialist))
    assert rows["register-sweep"]["state"] == "ok"
    assert rows["register-sweep"]["last_success_at"] is not None

    SweepRun.objects.create(
        started_at=now - timedelta(minutes=30),
        finished_at=now - timedelta(minutes=20),
        errors=[{"allikas": "x", "viga": "ühendus"}],
    )
    rows = _by_source(readers.data_freshness(specialist))
    assert rows["register-sweep"]["state"] == "attention"
    assert rows["register-sweep"]["last_completed_at"] is not None


def test_a_run_older_than_a_day_and_a_half_needs_attention(specialist, settings):
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    old = timezone.now() - timedelta(hours=40)
    SweepRun.objects.create(started_at=old, finished_at=old + timedelta(minutes=5))

    assert _by_source(readers.data_freshness(specialist))["register-sweep"]["state"] == "attention"


def test_a_switched_off_source_reads_disabled_not_fresh(specialist, settings):
    settings.REGISTER_SWEEP = False

    assert _by_source(readers.data_freshness(specialist))["register-sweep"]["state"] == "disabled"


def test_no_error_text_waiting_count_or_title_leaves(specialist, settings):
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    now = timezone.now()
    TopicCandidate.objects.create(
        title="Salajane eelnõu pealkiri", match_key="salajane", status=CandidateStatus.NEW
    )
    SweepRun.objects.create(
        started_at=now - timedelta(minutes=30),
        finished_at=now - timedelta(minutes=20),
        errors=[{"allikas": "mkm.example.internal", "viga": "Traceback secret"}],
    )
    WatchRun.objects.create(started_at=now - timedelta(minutes=30))

    text = json.dumps(readers.data_freshness(specialist), ensure_ascii=False)

    assert "Salajane" not in text
    assert "Traceback" not in text
    assert "mkm.example.internal" not in text
    assert "ootab" not in text
    for row in readers.data_freshness(specialist)["sources"]:
        assert set(row) == {
            "source",
            "label",
            "cadence",
            "state",
            "last_attempt_at",
            "last_success_at",
            "last_completed_at",
        }


def test_the_answer_says_nothing_was_fetched(specialist):
    assert "nothing was fetched" in readers.data_freshness(specialist)["note"]


def test_an_administrator_without_a_business_role_reads_nothing(administrator):
    with pytest.raises(NotFound):
        readers.data_freshness(administrator)

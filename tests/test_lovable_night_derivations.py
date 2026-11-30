"""Bounded Lovable diagnostics (audit R99 PERF-02, PERF-03; r103 PK-06).

PERF-03: every view of the Lovable nights loaded two whole stored readings
(~600 KB of JSON each at production scale), verified them and walked every
topic, in each of three workers, after every deploy and every new night. The
scheduled night now stores its derived comparison once
(`lovable_review.persist_night_derivations`, run by `manage.py lovable_sync run
--trigger scheduled`), and the pages read that row. A night whose row was never
stored says «puudub» — never zero, never an older night's answer.

PERF-02: «Valmisolek» printed every simulated plan row (3 MB at 1×, 8.8 MB at
3×). The per-Teema table is now one page of rows; the counts cover them all.

Every title, name and number is invented; nothing reaches Lovable.
"""

from __future__ import annotations

import datetime as dt
import tracemalloc
import uuid
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.core import views as core_views
from app.legacy_import import lovable_observability as obs
from app.legacy_import import lovable_review, lovable_sync
from app.legacy_import.lovable_review_models import LovableNightDerivation
from app.legacy_import.lovable_sync_models import (
    LovableSyncRun,
    LovableSyncSnapshot,
    SyncMode,
    SyncRunStatus,
)
from tests import factories
from tests.lovable_observability_support import Pilot, control, night_at, source_row

pytestmark = pytest.mark.django_db

LATER = night_at(3) + dt.timedelta(hours=2)
#: Production held 2,370 synchronised topics at r99; the audit's 3× world.
THREE_TIMES = 3 * 2_370


@pytest.fixture
def reader():
    return factories.UserFactory(display_name="Lugeja Näidis")


@pytest.fixture
def pilot():
    control(SyncMode.COMPARE)
    world = Pilot()
    world.add(501)
    world.add(502)
    return world


def _rows() -> list[tuple[Any, ...]]:
    return list(
        LovableNightDerivation.objects.order_by("key").values_list(
            "key", "verified", "baseline_verified", "changes", "after_ids", "derived_at"
        )
    )


def _pad(world: Pilot, n: int) -> None:
    """``n`` topics in every reading that no Teema holds: the reading's size at
    scale, without building thousands of Teemad."""
    for i in range(n):
        reference = f"2025_{10_000 + i}"
        row = source_row(reference, teema=f"Täidis {i} " + "x" * 120)
        world.bundles[reference] = {
            "row": row,
            "commencements": [],
            "responsible_changes": [],
            "stage_links": [],
        }


def _document_reads(queries: Any) -> list[str]:
    return [
        q["sql"]
        for q in queries.captured_queries
        if '"legacy_import_lovablesyncsnapshot"."document"' in q["sql"]
    ]


# ---------------------------------------------------------------------------
# PERF-03: the night stores its comparison once; the page reads it
# ---------------------------------------------------------------------------


def test_the_nightly_step_stores_each_night_once_and_a_second_call_writes_nothing(pilot):
    pilot.night(night_at(0), derive=False)
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1), derive=False)
    assert LovableNightDerivation.objects.count() == 0

    first = lovable_review.persist_night_derivations(now=night_at(1) + dt.timedelta(minutes=5))
    assert (first.written, first.kept, first.pruned) == (2, 0, 0)
    stored = _rows()

    again = lovable_review.persist_night_derivations(now=night_at(1) + dt.timedelta(hours=3))
    assert (again.written, again.kept, again.pruned) == (0, 2, 0)
    assert _rows() == stored  # nothing rewritten, not even the moment

    compared = LovableNightDerivation.objects.get(baseline_snapshot_id__isnull=False)
    assert compared.verified and compared.baseline_verified
    assert [field for _o, _n, _r, fields in compared.changes.values() for field, *_ in fields] == [
        "stage"
    ]
    first_night = LovableNightDerivation.objects.get(baseline_snapshot_id__isnull=True)
    assert first_night.verified and first_night.baseline_verified is None
    assert first_night.changes is None


def test_the_next_night_adds_only_its_own_row(pilot):
    pilot.night(night_at(0))
    pilot.night(night_at(1))
    keys = set(LovableNightDerivation.objects.values_list("key", flat=True))
    assert len(keys) == 2
    pilot.night(night_at(2))
    assert set(LovableNightDerivation.objects.values_list("key", flat=True)) > keys
    assert LovableNightDerivation.objects.count() == 3


def test_the_page_reads_the_stored_rows_and_never_the_readings(pilot, reader, monkeypatch):
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1))
    expected = lovable_review.nightly_history(reader, now=LATER)

    def unreachable(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a view re-derived a night from the stored readings")

    monkeypatch.setattr(lovable_review, "verify_snapshot", unreachable)
    monkeypatch.setattr(lovable_review, "night_delta", unreachable)
    lovable_review._DELTAS.clear()
    with CaptureQueriesContext(connection) as queries:
        history = lovable_review.nightly_history(reader, now=LATER)
    assert _document_reads(queries) == []
    newest = history.nights[0]
    assert newest.comparison == "COMPARED"
    assert [(t.reference, [f.name for f in t.fields]) for t in newest.topics] == [
        ("2026_501", ["stage"])
    ]
    assert [(n.comparison, n.message) for n in history.nights] == [
        (n.comparison, n.message) for n in expected.nights
    ]


def test_a_night_whose_comparison_was_never_stored_says_puudub_never_zero(pilot, reader):
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1), derive=False)

    newest = lovable_review.nightly_history(reader, now=LATER).nights[0]
    assert newest.comparison == lovable_review.NOT_STORED
    assert "puudub" in newest.message
    assert newest.topics == [] and newest.message != lovable_review.NO_CHANGES

    reading = obs.nights(reader, now=LATER).items[0]
    assert reading.comparison == lovable_review.NOT_STORED
    # The overview does not add the missing night in as zero changes.
    indicators = {i.key: i for i in obs.status(reader, now=LATER).indicators}
    changed = indicators["pilot_topics_changed"]
    assert "1 öö võrdlus puudub" in changed.denominator


def test_a_missing_night_is_not_answered_with_an_older_nights_comparison(pilot, reader):
    """Stale-as-current: night 2's row never stored, night 1's is — night 2
    must not show night 1's changes."""
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1))
    pilot.edit("2026_502", hetkeseis="Riigikogus")
    pilot.night(night_at(2), derive=False)

    newest, previous, _first = lovable_review.nightly_history(reader, now=LATER).nights
    assert newest.comparison == lovable_review.NOT_STORED and newest.topics == []
    assert previous.comparison == "COMPARED"
    assert [t.reference for t in previous.topics] == ["2026_501"]


def test_every_night_missing_leaves_the_overview_figure_unknown(pilot, reader):
    pilot.night(night_at(0), derive=False)
    pilot.night(night_at(1), derive=False)
    indicators = {i.key: i for i in obs.status(reader, now=LATER).indicators}
    for key in ("pilot_topics_changed", "changed_fields"):
        assert indicators[key].value is None, key
        assert "puudub" in indicators[key].unavailable_reason


def test_the_next_nights_step_fills_a_night_its_own_step_missed(pilot, reader):
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1), derive=False)
    pilot.night(night_at(2))
    by_day = {n.run.started_at: n for n in lovable_review.nightly_history(reader, now=LATER).nights}
    assert by_day[night_at(1)].comparison == "COMPARED"
    assert [t.reference for t in by_day[night_at(1)].topics] == ["2026_501"]


def test_a_reading_that_does_not_verify_is_stored_as_such_and_not_compared(pilot, reader):
    pilot.night(night_at(0))
    run = pilot.night(night_at(1), derive=False)
    snapshot = LovableSyncSnapshot.objects.get(run=run)
    snapshot.document = {**snapshot.document, "taken_at": "2000-01-01T00:00:00+00:00"}
    snapshot.save()
    lovable_review.persist_night_derivations(now=night_at(1) + dt.timedelta(minutes=5))

    row = LovableNightDerivation.objects.get(snapshot_id=snapshot.pk)
    assert row.verified is False and row.changes is None
    newest = lovable_review.nightly_history(reader, now=LATER).nights[0]
    assert newest.comparison == "NO_SNAPSHOT"
    assert newest.message == lovable_review.NOT_VERIFIABLE


def test_retention_takes_the_derived_values_with_the_reading(pilot):
    pilot.night(night_at(0))
    pilot.night(night_at(1))
    assert LovableNightDerivation.objects.count() == 2
    # Retention, exactly as the night runs it: the reading of night 0 goes.
    LovableSyncSnapshot.objects.filter(run__started_at=night_at(0)).delete()

    result = lovable_review.persist_night_derivations(now=night_at(1) + dt.timedelta(hours=1))
    # Both rows named night 0's reading (its own, and night 1's baseline).
    assert result.pruned == 2
    live = set(LovableSyncSnapshot.objects.values_list("pk", flat=True))
    for snapshot_id, baseline_id in LovableNightDerivation.objects.values_list(
        "snapshot_id", "baseline_snapshot_id"
    ):
        assert snapshot_id in live and (baseline_id is None or baseline_id in live)


def test_viewing_the_pages_writes_no_derivation(client, pilot, reader, settings):
    pilot.night(night_at(0), derive=False)
    pilot.night(night_at(1), derive=False)
    settings.REAL_DATA_ALLOWED = False
    client.force_login(reader)
    for view in ("oised", "ulevaade"):
        response = client.get(reverse("core:release_notes_lovable"), {"vaade": view})
        assert response.status_code in (200, 403)
    assert LovableNightDerivation.objects.count() == 0


# ---------------------------------------------------------------------------
# The step that writes it
# ---------------------------------------------------------------------------


@pytest.fixture
def one_off(settings, monkeypatch):
    """`manage.py lovable_sync run` with the one-off container's switches, the
    run itself replaced by a recorded night (nothing reaches Lovable)."""
    from app.legacy_import import lovable_source

    settings.LOVABLE_SYNC_ENABLED = True
    settings.REAL_DATA_ALLOWED = True
    monkeypatch.setattr(lovable_source, "load_config", lambda *_a, **_k: object())
    monkeypatch.setattr(lovable_source, "HttpTransport", lambda _config: object())


def _recent(days_ago: int) -> dt.datetime:
    return timezone.now() - dt.timedelta(days=days_ago, hours=1)


def test_the_scheduled_run_step_stores_the_nights_comparison(pilot, one_off, monkeypatch):
    pilot.night(_recent(2), derive=False)
    monkeypatch.setattr(
        lovable_sync, "run_sync", lambda **_kw: pilot.night(_recent(1), derive=False)
    )
    call_command("lovable_sync", "run", "--trigger", "scheduled")
    assert LovableNightDerivation.objects.count() == 2
    newest = LovableSyncRun.objects.order_by("-started_at").first()
    assert newest is not None and newest.status == SyncRunStatus.SUCCEEDED


def test_a_manual_run_stores_nothing(pilot, one_off, monkeypatch):
    from app.legacy_import.lovable_sync_models import SyncTrigger

    monkeypatch.setattr(
        lovable_sync,
        "run_sync",
        lambda **_kw: pilot.night(_recent(1), trigger=SyncTrigger.MANUAL, derive=False),
    )
    call_command("lovable_sync", "run", "--trigger", "manual")
    assert LovableNightDerivation.objects.count() == 0


def test_a_failing_derivation_never_changes_the_runs_outcome(pilot, one_off, monkeypatch, capsys):
    monkeypatch.setattr(
        lovable_sync, "run_sync", lambda **_kw: pilot.night(_recent(1), derive=False)
    )

    def broken(**_kw: Any) -> Any:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(lovable_review, "persist_night_derivations", broken)
    call_command("lovable_sync", "run", "--trigger", "scheduled")  # no SystemExit
    assert "night derivations FAILED RuntimeError" in capsys.readouterr().err
    assert LovableNightDerivation.objects.count() == 0


# ---------------------------------------------------------------------------
# At scale (the audit's 3× world)
# ---------------------------------------------------------------------------


def test_the_nights_at_three_times_scale_read_no_reading_and_stay_small(pilot, reader):
    _pad(pilot, THREE_TIMES)
    pilot.night(night_at(0))
    pilot.edit("2026_501", hetkeseis="Valitsuses")
    pilot.night(night_at(1))
    pilot.night(night_at(2))
    size = len(
        LovableSyncSnapshot.objects.filter(run__started_at=night_at(2))
        .values_list("document", flat=True)
        .get()
        .__repr__()
    )
    assert size > 2_000_000  # each reading is megabytes at this scale

    lovable_review._DELTAS.clear()
    tracemalloc.start()
    try:
        with CaptureQueriesContext(connection) as queries:
            history = lovable_review.nightly_history(reader, now=LATER)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert _document_reads(queries) == []
    assert [n.comparison for n in history.nights] == ["COMPARED", "COMPARED", "BASELINE"]
    # Two compared nights over 7,110-topic readings: the rows, not the readings.
    assert peak < 12_000_000, peak
    assert len(queries.captured_queries) <= 20, len(queries.captured_queries)


# ---------------------------------------------------------------------------
# PERF-02: «Valmisolek» shows one page of plan rows
# ---------------------------------------------------------------------------


def _plan_rows(n: int) -> list[dict[str, Any]]:
    return [
        {
            "reference": f"2026_{1000 + i}",
            "title": f"Näidisteema {i} " + "y" * 60,
            "matter_id": str(uuid.uuid4()),
            "matter_url": f"/teemad/{uuid.uuid4()}/",
            "field": "stage",
            "label": "Hetkeseis",
            "category": "MANUAL_REVIEW",
            "category_label": "Vajab ülevaatamist",
            "outcome": "REVIEW_REQUIRED",
            "reason": "",
            "reason_label": "Põhjus näidis",
        }
        for i in range(n)
    ]


@pytest.fixture
def heavy_readiness(monkeypatch):
    """A readiness whose simulation flags the audit's 3× night: 3 × 2,984
    plan rows (the 1× page was 2,984,742 bytes)."""
    real = obs.readiness
    rows = _plan_rows(3 * 2_984)

    def readiness(user: Any, *, now: dt.datetime | None = None) -> obs.Readiness:
        answer = real(user, now=now)
        answer.simulation_rows = rows
        answer.simulation = {"MANUAL_REVIEW": len(rows)}
        return answer

    monkeypatch.setattr(obs, "readiness", readiness)
    return rows


def test_valmisolek_at_three_times_scale_is_one_bounded_page(
    client, reader, heavy_readiness, settings
):
    settings.REAL_DATA_ALLOWED = False
    client.force_login(reader)
    url = reverse("core:release_notes_lovable")
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url, {"vaade": "valmisolek"})
    assert response.status_code == 200
    html = response.content.decode()
    assert len(response.content) < 200_000, len(response.content)
    assert html.count('<td><a href="/teemad/') == core_views.READINESS_ROWS_PAGE
    assert f"Teemade kaupa ({len(heavy_readiness)})" in html
    assert "leht=2" in html  # the rest is a page away, not dropped
    assert len(queries.captured_queries) <= 80, len(queries.captured_queries)


def test_valmisolek_last_page_shows_the_remaining_rows(client, reader, heavy_readiness, settings):
    settings.REAL_DATA_ALLOWED = False
    client.force_login(reader)
    pages = -(-len(heavy_readiness) // core_views.READINESS_ROWS_PAGE)
    response = client.get(
        reverse("core:release_notes_lovable"), {"vaade": "valmisolek", "leht": pages}
    )
    html = response.content.decode()
    remaining = len(heavy_readiness) - (pages - 1) * core_views.READINESS_ROWS_PAGE
    assert html.count('<td><a href="/teemad/') == remaining
    assert heavy_readiness[-1]["reference"] in html
    assert '<details class="lovtopic" open>' in html


def test_the_connector_still_gets_its_own_bounded_rows(reader, heavy_readiness):
    """The MCP reader keeps its own fitting (`readers._fit`); the page's paging
    does not change the service's answer."""
    assert len(obs.readiness(reader).simulation_rows) == len(heavy_readiness)

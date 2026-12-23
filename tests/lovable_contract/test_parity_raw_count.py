# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""Fresh parity's raw row-count cross-check (r103 PK-14, audit r99 INTA-07 (3)): synthetic only.

The fresh reading comes from the synchronisation's own reader (`lovable_source`), so a reader
defect reaches the night and the fresh comparison alike, and parity would agree with a wrong
reading. The second, minimal path (`parity_fresh._raw_counts`) counts the source's rows per
table and per Teema through the transport alone; what is proved here:

* a reader that loses rows (a commencement, a stage link, a topic in the index) makes exactly
  the comparisons those rows feed UNVERIFIED, with the table and the two counts as the reason,
  where without the check they were MATCH;
* with no drift every verdict, count and stored report is byte-identical to the comparison
  without the check, on every existing fresh-parity scenario;
* the second path only reads, and a refusal on it leaves the comparison UNVERIFIED."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import types

import pytest

from app.legacy_import import lovable_source, parity_fresh
from app.legacy_import.lovable_sync_models import LovableParityReport, SyncTrigger
from app.legacy_import.parity import oracle, verifier
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import AVA, ref, source_id
from tests.lovable_contract.world import lovable_row as row

pytestmark = pytest.mark.django_db

COMMENCEMENT = {"liik": "Kindla kuupäevaga jõustumine", "kuupaev": "2099-07-01"}


def _fresh(world, **kw):
    moment = world.runs[-1].started_at + dt.timedelta(hours=2)
    return parity_fresh.run_fresh(world.lovable, now=lambda: moment, pause=lambda _s: None, **kw)


def _next_night(world):
    return world.run(
        trigger=SyncTrigger.SCHEDULED, at=world.runs[-1].started_at + dt.timedelta(days=1)
    )


def _without_the_cross_check(monkeypatch):
    """The comparison as it was before PK-14: no second path, no drift."""
    monkeypatch.setattr(parity_fresh, "_raw_counts", lambda transport, ids: (0, {}))
    monkeypatch.setattr(parity_fresh, "count_drift", lambda *args: [])


def _reader_losing(monkeypatch, child: str, *, sid: str | None = None):
    """A reader defect: `lovable_source`'s cohort reader drops one child list (for one topic,
    or for all) — the class of defect that reaches the night and the fresh reading alike."""
    real = lovable_source._read_cohort

    def losing(transport, ids):
        cohort = real(transport, ids)
        for topic, bundle in cohort.items():
            if sid is None or topic == sid:
                bundle[child] = []
        return cohort

    monkeypatch.setattr(lovable_source, "_read_cohort", losing)


@pytest.fixture
def night(world):
    world.run(trigger=SyncTrigger.SCHEDULED)
    return world


# -- an injected drift makes the affected comparisons UNVERIFIED, never MATCH ----------------


def test_a_lost_commencement_row_is_unverified_with_the_reason_not_a_match(
    night, monkeypatch, caplog
):
    _reader_losing(monkeypatch, "commencements", sid=source_id(ref(1)))
    night.lovable.set_commencements(ref(1), [COMMENCEMENT])
    _next_night(night)  # the defect reached the night: Juristid holds no commencement either

    with monkeypatch.context() as blind:
        _without_the_cross_check(blind)
        before = _fresh(night, record=False)
    # Without the check the defect is invisible: both sides agree on a reading that lost a row.
    assert (ref(1), "commencements") not in before.unverified
    assert (ref(1), "commencements") not in before.mismatches

    with caplog.at_level(logging.WARNING, logger="app.legacy_import.parity_fresh"):
        report = _fresh(night)
    assert report.count_drift == [("topic_commencement", ref(1), 0, 1)]
    assert (ref(1), "commencements") in report.unverified
    assert report.counts[verifier.MATCH] == before.counts[verifier.MATCH] - 1
    assert report.counts[verifier.UNVERIFIED] == before.counts[verifier.UNVERIFIED] + 1
    # Only the field the lost row feeds: the Teema's title and owner are still compared.
    assert [p for p in report.unverified if p[0] == ref(1)] == [(ref(1), "commencements")]
    assert not report.clean and report.error == ""
    assert "topic_commencement rows for 2099_1: 0 in the reading, 1 at the source" in caplog.text
    stored = LovableParityReport.objects.get()
    assert [ref(1), "commencements"] in stored.unverified and stored.error == ""


def test_a_lost_stage_link_is_unverified_on_both_teemad_for_every_field_it_feeds(
    night, monkeypatch
):
    _reader_losing(monkeypatch, "stage_links")
    night.lovable.link(ref(1), ref(2))
    _next_night(night)

    report = _fresh(night)
    assert sorted(report.count_drift) == [
        ("topic_stage_link", ref(1), 0, 1),
        ("topic_stage_link", ref(2), 0, 1),
    ]
    fed = parity_fresh.fields_reached("topic_stage_link")
    assert fed == {"lifecycle", "step", "opinion_request"}
    for reference in (ref(1), ref(2)):
        unverified = {f for r, f in report.unverified if r == reference}
        assert unverified == fed, reference
    assert not {r for r, _ in report.unverified} - {ref(1), ref(2)}
    assert not report.clean


def test_an_index_that_lost_a_topic_makes_the_whole_comparison_unverified(night, monkeypatch):
    real = lovable_source._index
    monkeypatch.setattr(lovable_source, "_index", lambda transport: real(transport)[1:])

    report = _fresh(night)
    assert report.error == "ROW_COUNT_DRIFT" and not report.clean and not report.complete
    assert report.count_drift == [("topic", "*", 2, 3)]
    assert report.counts[verifier.MATCH] == 0
    assert report.counts[verifier.UNVERIFIED] == report.eligible
    stored = LovableParityReport.objects.get()
    assert stored.error == "ROW_COUNT_DRIFT" and stored.counts["MATCH"] == 0


def test_a_topic_row_the_reading_lost_is_unverified_whole(night, monkeypatch):
    real = lovable_source._read_cohort

    def losing(transport, ids):
        cohort = real(transport, ids)
        cohort.pop(source_id(ref(3)), None)
        return cohort

    monkeypatch.setattr(lovable_source, "_read_cohort", losing)
    report = _fresh(night)
    assert ("topic", ref(3), 0, 1) in report.count_drift
    assert {f for r, f in report.unverified if r == ref(3)} == {"*"}
    assert not {r for r, _ in report.unverified} - {ref(3)}
    assert not report.clean


def test_a_refusal_on_the_second_path_leaves_everything_unverified(night, monkeypatch):
    def refused(transport, ids):
        raise lovable_source.SourceError("HTTP_503", "unavailable")

    monkeypatch.setattr(parity_fresh, "_raw_counts", refused)
    report = _fresh(night)
    assert report.error == "HTTP_503" and not report.clean
    assert report.counts[verifier.MATCH] == 0 and report.counts[verifier.UNVERIFIED] == 3


def test_the_second_path_reads_only_and_only_key_columns(night):
    asked: list[tuple[str, tuple[str, ...]]] = []
    real = night.lovable.select

    def spy(table, columns, *, filters, order):
        asked.append((table, tuple(columns)))
        return real(table, columns, filters=filters, order=order)

    total, counts = parity_fresh._raw_counts(
        type("Spy", (), {"select": staticmethod(spy)})(), sorted(night.lovable.rows)
    )
    assert total == 3 and all(c["topic"] == 1 for c in counts.values())
    assert asked and night.lovable.writes == []
    for table, columns in asked:
        assert lovable_source.allowlisted(table, columns), (table, columns)
        assert set(columns) <= {"id", "topic_id", "prev_topic_id", "next_topic_id"}


def test_unverifiable_maps_each_table_to_the_fields_it_feeds():
    drift = [
        ("topic_commencement", ref(1), 0, 1),
        ("topic_stage_link", ref(1), 1, 2),
        ("topic_responsible_change", ref(2), 0, 1),
        ("topic", ref(3), 1, 0),
        ("topic_commencement", ref(3), 1, 0),
        ("topic", "*", 3, 4),
    ]
    assert parity_fresh.unverifiable(drift) == {
        ref(1): frozenset({"commencements", "lifecycle", "step", "opinion_request"}),
        ref(3): None,
    }
    # A responsible-person change feeds no compared field (`verifier.FIELD_INPUTS`): it is
    # reported as drift, and changes no verdict.
    assert parity_fresh.fields_reached("topic_responsible_change") == frozenset()


def test_verify_turns_every_verdict_on_a_distrusted_field_into_unverified(night):
    matter = night.matter(ref(2))
    type(matter).all_objects.filter(pk=matter.pk).update(title="Ainult Juristides muudetud")
    view = parity_fresh.stored_reading()[1]
    plain = verifier.verify(view, today=night.today)
    assert (ref(2), "title") in plain.mismatches
    distrusted = verifier.verify(
        view, today=night.today, unverifiable={ref(2): frozenset({"title"}), ref(1): None}
    )
    assert (ref(2), "title") in distrusted.unverified and distrusted.mismatches == []
    every_field_of_1 = {
        c.field for c in oracle.compare(view, today=night.today, references=[ref(1)])
    }
    assert every_field_of_1 and {f for r, f in distrusted.unverified if r == ref(1)} == (
        every_field_of_1
    )
    assert distrusted.counts[verifier.MATCH] < plain.counts[verifier.MATCH]
    # Nothing else moved: ref(3) is compared exactly as before.
    assert not {p for p in distrusted.unverified if p[0] == ref(3)}


# -- no drift: the report is byte-identical to the comparison without the check -------------


def _scenario_converged(world):
    pass


def _scenario_source_edit(world):
    world.lovable.edit(ref(2), teema="Lovable'is hiljem muudetud pealkiri")


def _scenario_juristid_side_difference(world):
    matter = world.matter(ref(3))
    type(matter).all_objects.filter(pk=matter.pk).update(title="Ainult Juristides muudetud")


def _scenario_new_topic(world):
    world.lovable.put(source_id(ref(9)), row(ref(9)), version=1)


def _scenario_retired_topic(world):
    world.lovable.soft_delete(ref(3))


def _scenario_held_closure(world):
    from app.matters.website_overview_services import plan_website_overview

    plan_website_overview(matter=world.matter(ref(1)), actor=world.person(AVA))
    world.lovable.edit(ref(1), hetkeseis="jõustunud", jargmiseks="", tegevuse_tahtaeg=None)
    _next_night(world)


def _scenario_children(world):
    world.lovable.set_commencements(ref(1), [COMMENCEMENT])
    world.lovable.link(ref(2), ref(3))
    _next_night(world)
    world.lovable.set_commencements(ref(2), [COMMENCEMENT, {"liik": "Üldises korras"}])


SCENARIOS = [
    _scenario_converged,
    _scenario_source_edit,
    _scenario_juristid_side_difference,
    _scenario_new_topic,
    _scenario_retired_topic,
    _scenario_held_closure,
    _scenario_children,
]


def _held_clock() -> types.SimpleNamespace:
    held = dt.datetime(2026, 11, 12, 3, 0, tzinfo=dt.UTC)

    class _Held(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return held

    names = {name: getattr(dt, name) for name in dir(dt) if not name.startswith("__")}
    return types.SimpleNamespace(**{**names, "datetime": _Held})


def _canonical_report(report: verifier.Report) -> str:
    return json.dumps(dataclasses.asdict(report), sort_keys=True, default=str)


def _canonical_stored() -> str:
    stored = LovableParityReport.objects.order_by("-id").values().first()
    stored.pop("id")
    return json.dumps(stored, sort_keys=True, default=str)


@pytest.mark.parametrize("sample", [0, 2], ids=["full", "sample"])
@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__[len("_scenario_") :])
def test_with_no_drift_the_report_is_byte_identical(night, monkeypatch, scenario, sample):
    scenario(night)
    # The reading's own clock (`take_snapshot` stamps `taken_at`, which the digest covers) is
    # held still, so two readings of an unchanged source are the same bytes.
    monkeypatch.setattr(lovable_source, "dt", _held_clock())
    checked = _fresh(night, sample=sample, seed="pk14")
    assert checked.count_drift == []  # the existing fixtures have no drift
    with_check = (_canonical_report(checked), _canonical_stored())

    with monkeypatch.context() as blind:
        _without_the_cross_check(blind)
        unchecked = _fresh(night, sample=sample, seed="pk14")
        without_check = (_canonical_report(unchecked), _canonical_stored())

    assert with_check == without_check

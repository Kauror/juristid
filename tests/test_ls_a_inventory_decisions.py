"""A person's decisions on the inventory's held rows, and the Teemad made of them
(docs/adr/0213 §17): `lovable_inventory decide`, the ``lovable-history-decided``
package, its enrolment, and what those Teemad must never bring a lawyer.

Lovable is a fake transport serving invented rows. Every title, name, reference
and identifier below is synthetic. A night over the new cohort is in
`tests/test_r4_authority.py` (`both_histories`).
"""

from __future__ import annotations

import datetime as dt
import io
import json
from contextlib import contextmanager
from typing import Any

import pytest
from django.apps import apps
from django.core import mail
from django.core.management import CommandError, call_command
from django.utils import timezone

from app.audit.enums import ChangeEventType, SecurityEventType
from app.audit.services import record_change_event, record_security_event
from app.legacy_import import (
    lovable_backfill,
    lovable_inventory_decisions,
    lovable_pilot,
    lovable_sync,
)
from app.legacy_import.lovable_backfill import build_package
from app.legacy_import.lovable_inventory import Category, InventoryError, build_ledger
from app.legacy_import.lovable_inventory_models import (
    LovableInventoryDecision,
    LovableInventoryRun,
)
from app.legacy_import.lovable_pilot import (
    DECIDED_HISTORY_COHORT,
    HISTORY_COHORT,
    LovablePilotError,
    package_digest,
    plan_digest,
)
from app.legacy_import.lovable_sync_models import LovableSyncState
from app.legacy_import.models import EvidencePilotRecord
from app.legacy_import.source_pages import MatterSourcePage, SourceMatchMethod
from app.matters.deletion import plan_matter_deletion, retire_for_source_replacement
from app.matters.enums import MatterOrigin
from app.matters.matter_create_services import create_imported_matter
from app.matters.models import Matter
from tests import factories
from tests.test_ls_a_inventory import (
    FakeLovable,
    archive_page,
    enrol_register,
    lovable_reference,
    onenote_link,
    reading,
    register_teema,
    row_of,
    sid,
    tombstone,
    topic,
)

pytestmark = pytest.mark.django_db

BACKUP = "sets/20261231T060000Z"
FREE = ("2019_2", "2019_3", "2017_4")


def _h(n: int, nr: str, **values: Any) -> dict[str, Any]:
    values.setdefault("title", f"Ajalooline näidisteema {n}")
    return topic(n, nr=nr, aasta=int(nr[:4]), **values)


def _source() -> FakeLovable:
    """2 and 3 look alike; 4 has its own archive page. 3 carries everything that
    would be work on an open Teema."""
    fake = FakeLovable(
        [
            _h(2, "2019_2", title="Pakendite näidiseelnõu"),
            _h(
                3,
                "2019_3",
                title="Pakendite näidiseelnõu",
                hetkeseis="Riigikogus",
                arvamuse_tahtaeg="2027-01-15",
                jargmiseks="Koostan arvamuse",
                tegevuse_tahtaeg="2027-01-10",
            ),
            _h(4, "2017_4", onenote_link=onenote_link(4)),
        ]
    )
    fake.children["topic_commencement"].append(
        {
            "id": "c-3",
            "topic_id": sid(3),
            "liik": "kuupaev",
            "kuupaev": "2027-01-05",
            "tapsustus": "",
            "position": 1,
        }
    )
    return fake


@pytest.fixture
def world(db, settings):
    """The three free topics beside every row a decision must not move."""
    settings.LOVABLE_PILOT_ENABLED = True
    settings.REAL_DATA_ALLOWED = True
    enrol_register()
    fake = _source()
    for row in (
        topic(1, operational=True, hetkeseis="Riigikogus", title="Registri teema"),
        _h(5, "2017_5", onenote_link=onenote_link(5)),
        _h(6, "2018_6", title="Hauakivi näidiseelnõu"),
        _h(7, "2018_7", title="Hauakivi näidiseelnõu"),
        _h(8, "2016_8"),
        _h(9, "2016_8", title="Teine sama numbriga"),
        _h(10, "2015_10", onenote_link=onenote_link(10)),
        _h(11, "2014_11"),
        topic(12, operational=True, hetkeseis="Riigikogus", title="Operatiivne näidiseelnõu"),
        topic(13, title="Operatiivne näidiseelnõu"),
    ):
        fake.topics[row["id"]] = row
    register = register_teema(1)
    archive_page(4)
    archive_page(10)
    MatterSourcePage.objects.create(
        matter=register, source_page=archive_page(5), match_method=SourceMatchMethod.MANUAL
    )
    tombstone(lovable_id=sid(6))
    gone = tombstone()
    record_security_event(
        event_type=SecurityEventType.REFERENCE_RELEASED,
        subject=gone,
        detail={"reference": "2015_10"},
    )
    return {"document": reading(fake), "register": register, "person": factories.UserFactory()}


def item(nr: str, kind: str = "NOT_SAME", **values: Any) -> dict[str, Any]:
    return {"nr": nr, "kind": kind, "reason": "näidis põhjus", **values}


def record(world, rows, tmp_path, *, expect: int | None = None, apply: bool = True):
    return lovable_inventory_decisions.record(
        world["document"],
        rows,
        expect=len(rows) if expect is None else expect,
        actor=world["person"],
        apply=apply,
        journal=tmp_path / "journal.json",
    )


def nothing_written(tmp_path) -> bool:
    return not (
        LovableInventoryDecision.objects.exists()
        or LovableInventoryRun.objects.exists()
        or (tmp_path / "journal.json").exists()
    )


def categories(world, *numbers: int) -> list[tuple[str, str]]:
    ledger = build_ledger(world["document"])
    return [(row_of(ledger, n).category, row_of(ledger, n).reason) for n in numbers]


def package_of(world, cohort: str = DECIDED_HISTORY_COHORT, **options: Any):
    ledger = build_ledger(world["document"])
    return build_package(world["document"], ledger, cohort=cohort, **options)


def apply_package(package: dict[str, Any], intent: str = DECIDED_HISTORY_COHORT):
    plan = lovable_backfill.plan(package)
    assert plan.problems == []
    return lovable_backfill.apply(
        package,
        operator_intent=intent,
        expect_package_sha256=plan.digest,
        expect_plan_sha256=plan_digest(plan),
        backup_set=BACKUP,
    )


def enrol(package: dict[str, Any], expect: int):
    return lovable_sync.enroll(
        cohort=DECIDED_HISTORY_COHORT,
        package_sha256=package_digest(package),
        expect=expect,
        reason="näidis",
    )


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def test_the_decisions_free_exactly_the_listed_rows(world, tmp_path):
    held = categories(world, 2, 3, 4)
    assert held == [
        (Category.POSSIBLE_DUPLICATE, "NEAR_IDENTICAL_TITLE"),
        (Category.POSSIBLE_DUPLICATE, "NEAR_IDENTICAL_TITLE"),
        (Category.ARCHIVE_UNLINKED, "ARCHIVE_PAGE_GUID"),
    ]
    rows = [item("2019_2"), {**item("2017_4"), "id": sid(4)}]
    rehearsal = record(world, rows, tmp_path, apply=False)
    assert (rehearsal.applied, rehearsal.count) == (False, 2)
    assert nothing_written(tmp_path)

    done = record(world, rows, tmp_path)
    assert done.by_kind == {"NOT_SAME": 2}
    assert done.was_held_as == {"ARCHIVE_PAGE_GUID": 1, "NEAR_IDENTICAL_TITLE": 1}
    assert categories(world, 2, 3, 4) == [
        (Category.ABSENT, "PROVEN_ABSENT"),
        (Category.POSSIBLE_DUPLICATE, "NEAR_IDENTICAL_TITLE"),  # its own decision is missing
        (Category.ABSENT, "ARCHIVE_PAGE_DECIDED"),
    ]
    assert row_of(build_ledger(world["document"]), 4).archive_pages  # kept on the row
    assert {d.actor for d in LovableInventoryDecision.objects.all()} == {world["person"]}


@pytest.mark.parametrize("expect", [0, 1, 3])
def test_another_count_than_expected_writes_nothing(world, tmp_path, expect):
    with pytest.raises(InventoryError) as refused:
        record(world, [item("2019_2"), item("2019_3")], tmp_path, expect=expect)
    assert refused.value.code == "COUNT_MISMATCH"
    assert nothing_written(tmp_path)


@pytest.mark.parametrize(
    ("row", "why"),
    [
        (item("2001_1"), "no such topic"),
        ({**item("2019_3"), "id": sid(2)}, "no such topic"),  # the id is another number's
        (item("2019_2"), "listed more than once"),
        (item("2016_8"), "several topics share this number"),
        (item("2026_901"), "a Teema already represents it"),
        (item("2018_6"), "tombstone"),  # its Lovable id is on a deleted Teema
        (item("2015_10"), "tombstone"),  # its number was a deleted Teema's
        (item("2015_10", "EXCLUDE"), "tombstone"),
        (item("2019_3", "LINK"), "exactly one Teema"),
        (item("2019_3", "LINK", teemad=["2001_1"]), "not one live Teema"),
        (item("2019_3", "EXCLUDE", teemad=["2026_901"]), "names no Teema"),
        (item("2019_3", teemad=["2026_901"]), "and no other: none"),
        (item("2017_5"), "every Teema the ledger offers"),  # a Teema links its page
    ],
)
def test_one_refused_row_refuses_the_whole_list(world, tmp_path, row, why):
    with pytest.raises(InventoryError, match=why) as refused:
        record(world, [item("2019_2"), row], tmp_path)
    assert refused.value.code == "DECISION_REFUSED"
    assert nothing_written(tmp_path)


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ({**item("2016_8"), "id": sid(8)}, "SOURCE_REFERENCE_SHARED"),  # a real collision
        (item("2026_912"), "OPERATIONAL"),  # the nightly synchronisation's
    ],
)
def test_a_decision_that_would_free_nothing_is_rolled_back(world, tmp_path, row, why):
    with pytest.raises(InventoryError, match=why) as refused:
        record(world, [item("2019_2"), row], tmp_path)
    assert refused.value.code == "DECISION_WITHOUT_EFFECT"
    assert nothing_written(tmp_path)


def test_a_failure_part_way_leaves_nothing(world, tmp_path, monkeypatch):
    saved = LovableInventoryDecision.save
    calls: list[int] = []

    def failing(self, *args: Any, **kwargs: Any) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("katkes")
        saved(self, *args, **kwargs)

    monkeypatch.setattr(LovableInventoryDecision, "save", failing)
    with pytest.raises(RuntimeError, match="katkes"):
        record(world, [item("2019_2"), item("2019_3")], tmp_path)
    assert len(calls) == 2 and nothing_written(tmp_path)


def test_a_failure_after_the_commit_keeps_the_journal(world, tmp_path, monkeypatch):
    """The lock's release fails once the decisions are saved: the file that can
    take them back must be there."""

    @contextmanager
    def unreleased():
        yield
        raise RuntimeError("lukku ei saanud vabastada")

    monkeypatch.setattr(lovable_inventory_decisions, "run_lock", unreleased)
    with pytest.raises(RuntimeError, match="vabastada"):
        record(world, [item("2019_2")], tmp_path)
    (saved,) = LovableInventoryDecision.objects.all()
    (listed,) = lovable_inventory_decisions.load_journal(tmp_path / "journal.json")
    assert listed["id"] == str(saved.pk)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_failure_in_another_hook_after_the_commit_keeps_the_journal(world, tmp_path, monkeypatch):
    """The transaction has committed although leaving it raises."""
    from django.db import transaction

    stored = lovable_inventory_decisions.store_run

    def with_a_hook(ledger):
        def failing() -> None:
            raise RuntimeError("hiljem katkes")

        transaction.on_commit(failing)
        return stored(ledger)

    monkeypatch.setattr(lovable_inventory_decisions, "store_run", with_a_hook)
    with pytest.raises(RuntimeError, match="hiljem katkes"):
        record(world, [item("2019_2")], tmp_path)
    assert LovableInventoryDecision.objects.count() == 1
    assert len(lovable_inventory_decisions.load_journal(tmp_path / "journal.json")) == 1


def test_a_failure_between_the_journal_and_the_commit_leaves_none(world, tmp_path, monkeypatch):
    written = lovable_inventory_decisions._journal.write

    def failing(self, body: dict[str, Any]) -> None:
        written(self, body)
        assert (tmp_path / "journal.json").exists()
        raise RuntimeError("katkes enne salvestamist")

    monkeypatch.setattr(lovable_inventory_decisions._journal, "write", failing)
    with pytest.raises(RuntimeError, match="enne salvestamist"):
        record(world, [item("2019_2")], tmp_path)
    assert nothing_written(tmp_path)


def test_an_unwritable_journal_stops_the_apply_and_is_never_overwritten(world, tmp_path):
    journal = tmp_path / "journal.json"
    journal.write_text("varasem", encoding="utf-8")
    with pytest.raises(InventoryError, match="journal cannot be written"):
        record(world, [item("2019_2")], tmp_path)
    assert journal.read_text(encoding="utf-8") == "varasem"
    assert not LovableInventoryDecision.objects.exists()


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "{",
        '{"decisions": [{"nr": "2019_2", "kind": "NOT_SAME"}]}',
        '{"decisions": [{"nr": "2019_2", "kind": "WITHDRAWN", "reason": "x"}]}',
        '{"decisions": [{"kind": "NOT_SAME", "reason": "x"}]}',
        '{"decisions": [{"nr": "2019_2", "kind": "NOT_SAME", "reason": "x", "pealkiri": "y"}]}',
        '{"decisions": [{"nr": 2019, "kind": "NOT_SAME", "reason": "x"}]}',
        '{"decisions": [{"nr": "2019_2", "kind": "RECREATE", "reason": "x"}]}',
        '{"decisions": [{"nr": "2019_2", "kind": "NOT_SAME", "reason": "x", "copy": "y"}]}',
    ],
)
def test_a_malformed_list_is_refused(tmp_path, text):
    path = tmp_path / "list.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InventoryError):
        lovable_inventory_decisions.load_list(path)


def test_a_teema_on_the_archive_page_is_settled_only_as_the_person_saw_it(world, tmp_path):
    record(world, [item("2017_5", teemad=["2026_901"])], tmp_path)
    assert categories(world, 5) == [(Category.ABSENT, "ARCHIVE_PAGE_DECIDED")]
    # Another Teema is linked to the page afterwards: nobody decided on that one.
    page = MatterSourcePage.objects.get(matter=world["register"]).source_page
    MatterSourcePage.objects.create(
        matter=factories.MatterFactory(), source_page=page, match_method=SourceMatchMethod.MANUAL
    )
    assert categories(world, 5) == [(Category.ARCHIVE_UNLINKED, "ARCHIVE_PAGE_GUID")]
    selection = package_of(world)
    assert selection.package is None
    assert ("2017_5", "NOT_ABSENT") in {(i["reference"], i["reason"]) for i in selection.left_out}


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------


def undo(world, journal, *, expect: int, apply: bool = True):
    return lovable_inventory_decisions.undo(
        lovable_inventory_decisions.load_journal(journal),
        expect=expect,
        actor=world["person"],
        reason="eksitus",
        apply=apply,
    )


def test_undo_takes_back_the_journals_decisions_with_later_ones(world, tmp_path):
    before = categories(world, 2, 3, 4)
    record(world, [item("2019_2"), item("2017_4")], tmp_path)
    decided = package_of(world).package
    journal = tmp_path / "journal.json"
    with pytest.raises(InventoryError, match="not the 3 expected"):
        undo(world, journal, expect=3)
    undo(world, journal, expect=2, apply=False)
    assert LovableInventoryDecision.objects.count() == 2

    undo(world, journal, expect=2)
    assert LovableInventoryDecision.objects.count() == 4  # nothing deleted: superseded
    assert categories(world, 2, 3, 4) == before
    assert row_of(build_ledger(world["document"]), 2).decision is None
    # A package built on the decisions is stale now.
    problems = lovable_backfill.plan(decided).problems
    assert any(lovable_backfill.DECISIONS_CHANGED in p for p in problems)
    with pytest.raises(InventoryError, match="does not stand any more"):
        undo(world, journal, expect=2)
    # An undone topic can be decided again.
    journal.unlink()
    record(world, [item("2019_2", "EXCLUDE")], tmp_path)
    assert categories(world, 2) == [(Category.EXCLUDED, "DECIDED_EXCLUDE")]


def test_an_altered_journal_is_refused(world, tmp_path):
    record(world, [item("2019_2")], tmp_path)
    journal = tmp_path / "journal.json"
    journal.write_text(journal.read_text(encoding="utf-8").replace("2019_2", "2019_3"))
    with pytest.raises(InventoryError, match="unaltered"):
        lovable_inventory_decisions.load_journal(journal)


def test_undo_is_refused_once_a_teema_carries_the_topic(world, tmp_path):
    record(world, [item("2019_2")], tmp_path)
    apply_package(package_of(world).package)
    with pytest.raises(InventoryError, match="a Teema already carries the topic"):
        undo(world, tmp_path / "journal.json", expect=1)


# ---------------------------------------------------------------------------
# The package and its cohort
# ---------------------------------------------------------------------------


def test_each_historical_package_holds_only_its_own_topics(world, tmp_path):
    record(world, [item("2019_2"), item("2017_4")], tmp_path)
    decided = package_of(world)
    assert sorted(decided.selected) == ["2017_4", "2019_2"]
    assert decided.package["cohort"] == decided.report()["cohort"] == DECIDED_HISTORY_COHORT
    assert lovable_backfill.validate(decided.package) == []
    left = {i["reference"]: i["reason"] for i in decided.left_out}
    assert left["2014_11"] == "NOT_DECIDED"
    ordinary = package_of(world, HISTORY_COHORT)
    assert ordinary.selected == ["2014_11"]
    assert {i["reference"] for i in ordinary.left_out if i["reason"] == "IN_DECIDED_COHORT"} == {
        "2019_2",
        "2017_4",
    }
    # Relabelled, an undecided topic is still refused by the plan every step uses.
    relabelled = {**ordinary.package, "cohort": DECIDED_HISTORY_COHORT}
    assert any("no person decided" in p for p in lovable_backfill.plan(relabelled).problems)


def test_a_tombstone_keeps_a_topic_out_even_if_a_decision_is_written_past_the_command(world):
    """The gate is the backfill's own, not only the command's."""
    for n in (6, 10):
        LovableInventoryDecision.objects.create(
            source_id=sid(n),
            decision="NOT_SAME",
            reason="mööda käsust",
            actor=world["person"],
            decided_at=timezone.now(),
        )
    selection = package_of(world)
    assert selection.package is None
    left = {i["reference"]: i["reason"] for i in selection.left_out}
    assert left["2018_6"] == left["2015_10"] == "TOMBSTONE_HELD"


def test_the_decided_teemad_are_created_closed_and_enrolled_beside_the_history(world, tmp_path):
    ordinary = package_of(world, HISTORY_COHORT).package
    apply_package(ordinary, HISTORY_COHORT)
    lovable_sync.enroll(
        cohort=HISTORY_COHORT,
        package_sha256=package_digest(ordinary),
        expect=1,
        reason="varasem ajalugu",
    )
    record(world, [item(nr) for nr in FREE], tmp_path)
    package = package_of(world).package
    with pytest.raises(LovablePilotError, match=f"--operator-intent {DECIDED_HISTORY_COHORT}"):
        apply_package(package, HISTORY_COHORT)
    assert lovable_backfill.dry_run(package).verify.ok
    report = apply_package(package)
    assert report.written["MATTER"] == 3 and report.verify.ok
    assert report.fingerprint_before == report.fingerprint_after
    assert lovable_backfill.verify(package).checked == 3
    assert apply_package(package).already_applied is True

    done = enrol(package, 3)
    assert done.seeded == 3
    assert lovable_sync.expected_cohorts()[HISTORY_COHORT] == 1
    assert lovable_sync.expected_cohorts()[DECIDED_HISTORY_COHORT] == 3
    created = Matter.objects.filter(lovable_sync_state__cohort=DECIDED_HISTORY_COHORT)
    assert sorted(m.display_reference for m in created) == sorted(FREE)
    for matter in created:
        assert (matter.is_open, matter.record_mode) == (False, "ARCHIVE")
        assert matter.shows_register_archive_notice is False
    assert enrol(package, 3).already is True
    assert {row_of(build_ledger(world["document"]), n).reason for n in (2, 3, 4)} == {
        "EXACT_ENROLLED"
    }


def test_the_overview_adds_the_two_historical_cohorts_up():
    from app.legacy_import.sync_admin import history_part

    one = {"checked": 5, "review": 2, "import_held": 1, "import_held_fields": 3, "activity": {}}
    two = {"checked": 3, "review": 1, "import_held": 0, "import_held_fields": 0, "activity": {}}
    assert history_part({"by_cohort": {HISTORY_COHORT: one}}) == one
    both = history_part({"by_cohort": {HISTORY_COHORT: one, DECIDED_HISTORY_COHORT: two}})
    assert both == {"checked": 8, "review": 3, "import_held": 1, "import_held_fields": 3}
    assert history_part({"by_cohort": {"lovable-register": one}}) is None


# ---------------------------------------------------------------------------
# A topic whose earlier Teema was only a deleted import copy
# ---------------------------------------------------------------------------

REPLACED = {"source": "LOVABLE_REPLACEMENT", "cohort": "lovable-register"}
NO_WORK = {"documents": 0, "opinions": 0, "entries": 0}
IMPORT_ROWS = {
    "search.SearchDocument": 1,
    "matters.Matter_legal_instruments": 1,
    "legacy_import.LovableSyncState": 1,
    "legacy_import.EvidencePilotRecord": 2,
    "legacy_import.MatterSourceReference": 2,
    "legacy_import.LovableSyncBaselineArchive": 1,
}


def import_record(matter: Matter, kind: str, lovable_id: str) -> None:
    EvidencePilotRecord.objects.create(
        pilot="lovable-pilot" if kind == "MATTER" else "lovable-operational",
        pilot_version="2.0",
        package_sha256="e" * 64,
        record_key=f"{kind}-{matter.pk}",
        record_kind=kind,
        matter=matter,
        target_model="matters.Matter",
        target_id=matter.pk,
        evidence={"lovable_id": lovable_id},
    )


def import_copy(n: int = 20, reference: str = "2018_20", **wrong: Any) -> Matter:
    """The tombstone the register replacement left of an import copy of topic ``n``,
    written fact by fact so that a test can make exactly one of them ``wrong``."""
    m = factories.MatterFactory(origin=wrong.get("origin", MatterOrigin.LEGACY_IMPORT))
    for kind in wrong.get("kinds", ("MATTER", "REBASE")):
        import_record(m, kind, wrong.get("lovable_id", sid(n)))
    record_change_event(
        event_type=ChangeEventType.MATTER_CREATED, matter=m, actor=wrong.get("created_by")
    )
    if "event" in wrong:
        record_change_event(event_type=wrong["event"], matter=m)
    year, number = wrong.get("number", (None, None))
    Matter.all_objects.filter(pk=m.pk).update(
        deleted_at=timezone.now(),
        deleted_by=wrong.get("deleted_by"),
        reference_year=year,
        reference_number=number,
    )
    record_change_event(
        event_type=ChangeEventType.MATTER_DELETED,
        matter=m,
        actor=wrong.get("event_actor"),
        payload={
            "reference": wrong.get("payload_reference", reference),
            "counts": wrong.get("counts", NO_WORK),
            "rows": wrong.get("rows", IMPORT_ROWS),
            "provenance": wrong.get("provenance", REPLACED),
        },
    )
    for kind, times, actor in (
        (SecurityEventType.MATTER_DELETED, wrong.get("deletions", 1), "deletion_actor"),
        (SecurityEventType.REFERENCE_RELEASED, wrong.get("releases", 1), "release_actor"),
    ):
        for _ in range(times):
            record_security_event(
                event_type=kind,
                actor=wrong.get(actor),
                subject=m,
                detail={"reference": wrong.get("audit_reference", reference)},
            )
    return m


def again(copy: Any, nr: str = "2018_20", **values: Any) -> dict[str, Any]:
    return item(nr, "RECREATE", copy=str(getattr(copy, "pk", copy)), **values)


@pytest.fixture
def copied(world):
    """20 is held only by its deleted copy; 22 also by a title and an archive page."""
    fake = _source()
    for row in (
        _h(20, "2018_20", title="Kopeeritud näidiseelnõu"),
        _h(21, "2018_21", title="Sadamate näidiseelnõu"),
        _h(22, "2018_22", title="Sadamate näidiseelnõu", onenote_link=onenote_link(22)),
        topic(24, operational=True, hetkeseis="Riigikogus", title="Operatiivne koopia"),
        _h(25, "2018_25", title="Jagatud numbriga"),
        _h(26, "2018_25", title="Teine jagatud numbriga"),
    ):
        fake.topics[row["id"]] = row
    page = MatterSourcePage.objects.create(
        matter=world["register"],
        source_page=archive_page(22),
        match_method=SourceMatchMethod.MANUAL,
    )
    return {**world, "document": reading(fake), "page": page.source_page}


def decide_past_the_command(world, copy: Any, n: int = 20, kind: str = "RECREATE") -> None:
    LovableInventoryDecision.objects.create(
        source_id=sid(n),
        reference=f"2018_{n}",
        decision=kind,
        matter_id=copy.pk if kind == "RECREATE" else None,
        reason="mööda käsust",
        actor=world["person"],
        decided_at=timezone.now(),
    )


def test_the_replacement_itself_leaves_a_provable_copy(copied, tmp_path):
    """The proof reads what the real import and the real retirement write."""
    m = create_imported_matter(
        title="Kopeeritud näidiseelnõu", reference_year=2018, reference_number=20
    )
    import_record(m, "MATTER", sid(20))
    import_record(m, "REBASE", sid(20))
    lovable_reference(m, 20)
    LovableSyncState.objects.create(
        matter=m, source_id=sid(20), reference="2018_20", cohort="lovable-operational"
    )
    retire_for_source_replacement(
        matter=m, provenance=REPLACED, expected_digest=plan_matter_deletion(m).digest
    )
    Matter.all_objects.filter(pk=m.pk).update(reference_year=None, reference_number=None)
    record_security_event(
        event_type=SecurityEventType.REFERENCE_RELEASED,
        subject=m,
        detail={"reference": "2018_20", "tombstone": str(m.pk)},
    )
    record(copied, [again(m)], tmp_path)
    assert package_of(copied).selected == ["2018_20"]


def test_a_proven_import_copy_is_created_again_under_its_own_number(copied, tmp_path):
    copy = import_copy()
    row = row_of(build_ledger(copied["document"]), 20)
    assert {"TOMBSTONE_UUID", "TOMBSTONE_REFERENCE"} <= set(row.notes)
    done = record(copied, [item("2019_2"), again(copy)], tmp_path)
    assert done.by_kind == {"NOT_SAME": 1, "RECREATE": 1}
    decision = LovableInventoryDecision.objects.get(decision="RECREATE")
    assert (decision.matter_id, decision.actor) == (copy.pk, copied["person"])

    package = package_of(copied).package
    assert "2018_20" not in package_of(copied, HISTORY_COHORT).selected
    before = Matter.all_objects.filter(pk=copy.pk).values().get()
    report = apply_package(package)
    assert report.written["MATTER"] == 2 and report.verify.ok
    created = Matter.objects.get(reference_year=2018, reference_number=20)
    assert created.pk != copy.pk and not created.is_open
    assert Matter.all_objects.filter(pk=copy.pk).values().get() == before
    # The proof still holds afterwards: verify, a second apply and the enrolment.
    assert lovable_backfill.verify(package).ok
    assert apply_package(package).already_applied is True
    assert enrol(package, 2).seeded == 2
    assert row_of(build_ledger(copied["document"]), 20).reason == "EXACT_ENROLLED"


OTHER_NUMBER = "another number"


@pytest.mark.parametrize(
    ("wrong", "why"),
    [
        ({"origin": MatterOrigin.NATIVE}, "not created by an import"),
        ({"created_by": "person"}, "a person is named in the copy's history"),
        ({"event_actor": "person"}, "a person is named in the copy's history"),
        ({"deleted_by": "person"}, "a person deleted the copy"),
        ({"deletion_actor": "person"}, "a person is named in the security audit"),
        ({"release_actor": "person"}, "a person is named in the security audit"),
        ({"event": ChangeEventType.MATTER_TITLE_CHANGED}, "not exactly its creation"),
        ({"event": ChangeEventType.MATTER_CREATED}, "not exactly its creation"),
        ({"provenance": None}, "replacement did not delete"),
        ({"provenance": {"source": "MUU"}}, "replacement did not delete"),
        ({"counts": {**NO_WORK, "entries": 1}}, "held documents, opinions"),
        ({"counts": {}}, "held documents, opinions"),
        ({"counts": None}, "held documents, opinions"),
        ({"counts": {"entries": "0"}}, "held documents, opinions"),
        ({"rows": {**IMPORT_ROWS, "documents.Document": 1}}, "an import does not write"),
        ({"rows": {**IMPORT_ROWS, "workflow.NextAction": 1}}, "an import does not write"),
        ({"rows": {}}, "an import does not write"),
        ({"releases": 0}, "exactly one release"),
        ({"releases": 2}, "exactly one release"),
        ({"deletions": 0}, "exactly one deletion"),
        ({"deletions": 2}, "exactly one deletion"),
        ({"payload_reference": "2018_99"}, OTHER_NUMBER),
        ({"audit_reference": "2018_99"}, OTHER_NUMBER),
        ({"number": (2018, 20)}, "still holds a number"),
        ({"lovable_id": sid(21)}, "name another Lovable topic"),
        ({"kinds": ("MATTER",)}, "exactly its two import records"),
        ({"kinds": ("REBASE", "REBASE")}, "exactly its two import records"),
        ({"kinds": ("MATTER", "REBASE", "NEXT_ACTION")}, "exactly its two import records"),
        ({"kinds": ()}, "exactly its two import records"),
    ],
)
def test_anything_but_a_proven_import_copy_is_refused(copied, tmp_path, wrong, why):
    person = copied["person"]
    if "kinds" in wrong and wrong["kinds"] == ("REBASE", "REBASE"):
        copy = import_copy(kinds=("REBASE",))
        EvidencePilotRecord.objects.create(
            pilot="lovable-register", pilot_version="3.0", package_sha256="f" * 64,
            record_key="teine", record_kind="REBASE", matter=copy, evidence={"lovable_id": sid(20)},
        )  # fmt: skip
    else:
        copy = import_copy(**{k: person if v == "person" else v for k, v in wrong.items()})
    with pytest.raises(InventoryError, match=why) as refused:
        record(copied, [item("2019_2"), again(copy)], tmp_path)
    assert refused.value.code == "DECISION_REFUSED"
    assert nothing_written(tmp_path)
    # The same proof keeps it out of the package when the command was passed by.
    decide_past_the_command(copied, copy)
    selection = package_of(copied)
    assert selection.package is None
    (left,) = [i for i in selection.left_out if i["reference"] == "2018_20"]
    assert left["reason"] == "TOMBSTONE_HELD" and left["detail"]


@pytest.mark.parametrize("column", ["acting_persona", "authenticated_principal"])
def test_a_person_named_only_by_the_session_is_a_person(copied, tmp_path, monkeypatch, column):
    """No actor on the events, but the session that wrote them was somebody's."""
    from app.audit import services

    with monkeypatch.context() as patched:
        patched.setattr(services, "_provenance_fields", lambda: {column: copied["person"]})
        copy = import_copy()
    with pytest.raises(InventoryError, match="a person is named in the copy's history"):
        record(copied, [again(copy)], tmp_path)
    assert nothing_written(tmp_path)


def test_a_copy_that_is_not_a_deleted_teema_is_refused(copied, tmp_path):
    import_copy()
    for named in (copied["register"], "00000000-0000-4000-8000-00000000abcd", "2018_20"):
        with pytest.raises(InventoryError, match=r"not a deleted Teema|not named by its id"):
            record(copied, [again(named)], tmp_path)
    assert nothing_written(tmp_path)


def test_another_topics_copy_is_refused(copied, tmp_path):
    import_copy()
    other = import_copy(21, "2018_21")
    with pytest.raises(InventoryError, match="name another Lovable topic"):
        record(copied, [again(other)], tmp_path)
    assert nothing_written(tmp_path)


def test_a_second_tombstone_of_the_topic_or_its_number_is_refused(copied, tmp_path):
    copy = import_copy()
    second = tombstone(lovable_id=sid(20))
    with pytest.raises(InventoryError, match="another deleted Teema held this topic"):
        record(copied, [again(copy)], tmp_path)
    EvidencePilotRecord.objects.filter(matter=second).delete()
    Matter.all_objects.filter(pk=second.pk).update(reference_year=2018, reference_number=20)
    with pytest.raises(InventoryError, match="another deleted Teema held this topic"):
        record(copied, [again(copy)], tmp_path)
    Matter.all_objects.filter(pk=second.pk).update(reference_year=None, reference_number=None)
    record_security_event(
        event_type=SecurityEventType.MATTER_DELETED, subject=second, detail={"reference": "2018_20"}
    )
    with pytest.raises(InventoryError, match="names another Teema"):
        record(copied, [again(copy)], tmp_path)
    assert nothing_written(tmp_path)


def test_a_copy_with_something_more_in_the_audit_or_the_synchronisation_is_refused(
    copied, tmp_path
):
    copy = import_copy()
    reference = lovable_reference(copy, 20)
    with pytest.raises(InventoryError, match="still holds synchronisation records"):
        record(copied, [again(copy)], tmp_path)
    type(reference)._base_manager.filter(pk=reference.pk).delete()
    record_security_event(event_type=SecurityEventType.IMPORT_RUN, subject=copy)
    with pytest.raises(InventoryError, match="something else about the copy"):
        record(copied, [again(copy)], tmp_path)
    assert nothing_written(tmp_path)


@pytest.mark.parametrize("kind", ["NOT_SAME", "LINK", "EXCLUDE"])
def test_no_other_decision_frees_a_proven_copys_topic(copied, tmp_path, kind):
    copy = import_copy()
    teemad = {"teemad": ["2026_901"]} if kind == "LINK" else {}
    with pytest.raises(InventoryError, match=f"{kind} never frees it"):
        record(copied, [item("2018_20", kind, **teemad)], tmp_path)
    decide_past_the_command(copied, copy, kind=kind)
    assert package_of(copied).package is None


def test_a_recreation_frees_nothing_but_the_tombstone(copied, tmp_path):
    with pytest.raises(InventoryError, match="not a deleted Teema"):
        record(copied, [again(copied["register"], "2019_3")], tmp_path)  # no tombstone at all
    operational = import_copy(24, "2026_924")
    with pytest.raises(InventoryError, match="OPERATIONAL") as refused:
        record(copied, [again(operational, "2026_924")], tmp_path)
    assert refused.value.code == "DECISION_WITHOUT_EFFECT"
    shared = import_copy(25, "2018_25")
    with pytest.raises(InventoryError, match="SOURCE_REFERENCE_SHARED"):
        record(copied, [{**again(shared, "2018_25"), "id": sid(25)}], tmp_path)
    assert nothing_written(tmp_path)


def test_a_recreation_also_settles_the_title_and_the_archive_page(copied, tmp_path):
    copy = import_copy(22, "2018_22")
    assert categories(copied, 22) == [(Category.ARCHIVE_UNLINKED, "ARCHIVE_PAGE_GUID")]
    with pytest.raises(InventoryError, match="every Teema the ledger offers"):
        record(copied, [again(copy, "2018_22")], tmp_path)
    record(copied, [again(copy, "2018_22", teemad=["2026_901"])], tmp_path)
    row = row_of(build_ledger(copied["document"]), 22)
    assert (row.category, row.reason) == (Category.ABSENT, "ARCHIVE_PAGE_DECIDED")
    assert "DECIDED_RECREATE" in row.notes and row.candidates == []
    package = package_of(copied).package
    assert apply_package(package).written["MATTER"] == 1


def test_a_teema_linked_to_the_page_later_holds_a_recreation_again(copied, tmp_path):
    copy = import_copy(22, "2018_22")
    record(copied, [again(copy, "2018_22", teemad=["2026_901"])], tmp_path)
    MatterSourcePage.objects.create(
        matter=factories.MatterFactory(),
        source_page=copied["page"],
        match_method=SourceMatchMethod.MANUAL,
    )
    assert categories(copied, 22) == [(Category.ARCHIVE_UNLINKED, "ARCHIVE_PAGE_GUID")]
    assert package_of(copied).package is None


def test_a_recreation_is_undone_like_the_others(copied, tmp_path):
    copy = import_copy()
    record(copied, [again(copy)], tmp_path)
    package = package_of(copied).package
    undo(copied, tmp_path / "journal.json", expect=1)
    assert row_of(build_ledger(copied["document"]), 20).decision is None
    assert package_of(copied).package is None
    assert lovable_backfill.plan(package).problems
    (tmp_path / "journal.json").unlink()
    record(copied, [again(copy)], tmp_path)
    apply_package(package_of(copied).package)
    with pytest.raises(InventoryError, match="a Teema already carries the topic"):
        undo(copied, tmp_path / "journal.json", expect=1)


def test_the_plan_and_the_apply_prove_the_copy_again(copied, tmp_path):
    copy = import_copy()
    record(copied, [again(copy)], tmp_path)
    package = package_of(copied).package
    plan = lovable_backfill.plan(package)
    assert plan.problems == [] and plan.database_state == "ready"
    # Something turns up on the copy between the plan and the apply.
    record_change_event(
        event_type=ChangeEventType.MATTER_TITLE_CHANGED, matter=copy, actor=copied["person"]
    )
    for problems in (
        lovable_backfill.plan(package).problems,
        lovable_pilot.build_plan(package).problems,  # whichever command carries it
    ):
        assert any("a person is named in the copy's history" in p for p in problems)
    with pytest.raises(LovablePilotError):
        lovable_pilot.apply_plan(
            plan,
            operator_intent=DECIDED_HISTORY_COHORT,
            expect_package_sha256=plan.digest,
            expect_plan_sha256=plan_digest(plan),
            backup_set=BACKUP,
        )
    assert not Matter.objects.filter(reference_year=2018, reference_number=20).exists()


def test_the_importers_own_gate_lets_only_the_proven_topic_past(copied, tmp_path, monkeypatch):
    """The reference gate asks for the proof itself, not only the backfill's rules."""
    copy = import_copy()
    record(copied, [again(copy)], tmp_path)
    package = package_of(copied).package
    monkeypatch.setattr(lovable_backfill, "decision_problems", lambda _package: [])
    assert lovable_pilot.build_plan(package).collisions == []
    # The other historical cohort, and a copy that is no longer proven.
    other = {**package, "cohort": HISTORY_COHORT}
    assert lovable_pilot.build_plan(other).collisions == ["2018_20"]
    record_change_event(event_type=ChangeEventType.MATTER_TITLE_CHANGED, matter=copy)
    assert lovable_pilot.build_plan(package).collisions == ["2018_20"]


def test_the_plan_refuses_a_not_same_topic_a_deleted_teema_held(copied, tmp_path):
    record(copied, [item("2019_2")], tmp_path)
    package = package_of(copied).package
    assert lovable_backfill.plan(package).problems == []
    tombstone(lovable_id=sid(2))
    assert any("a deleted Teema held" in p for p in lovable_backfill.plan(package).problems)


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def test_the_command_from_the_list_to_the_package_and_back(world, tmp_path, settings):
    saved, listed = tmp_path / "reading.json", tmp_path / "list.json"
    journal = tmp_path / "j.json"
    saved.write_text(json.dumps(world["document"]), encoding="utf-8")
    listed.write_text(json.dumps({"decisions": [item(nr) for nr in FREE]}), encoding="utf-8")
    decide = [
        "lovable_inventory", "decide", "--document", str(saved), "--list", str(listed),
        "--expect-count", "3", "--actor", world["person"].upn, "--json",
    ]  # fmt: skip
    out = io.StringIO()
    call_command(*decide, stdout=out)
    assert json.loads(out.getvalue())["applied"] is False
    assert not LovableInventoryDecision.objects.exists()
    with pytest.raises(CommandError, match="needs --journal"):
        call_command(*decide, "--apply")
    settings.REAL_DATA_ALLOWED = False
    with pytest.raises(CommandError, match="REAL_DATA_ALLOWED"):
        call_command(*decide, "--apply", "--journal", str(journal))
    settings.REAL_DATA_ALLOWED = True
    call_command(*decide, "--apply", "--journal", str(journal), stdout=io.StringIO())
    assert LovableInventoryDecision.objects.count() == 3

    package = ["lovable_inventory", "backfill", "--step", "package", "--document", str(saved)]
    call_command(
        *package, "--out", str(tmp_path / "p"), "--cohort", DECIDED_HISTORY_COHORT,
        stdout=io.StringIO(),
    )  # fmt: skip
    built = json.loads((tmp_path / "p" / "package.json").read_text(encoding="utf-8"))
    assert (built["cohort"], built["expected_topics"]) == (DECIDED_HISTORY_COHORT, 3)

    undo_ = [
        "lovable_inventory", "decide", "--undo", str(journal), "--expect-count", "3",
        "--actor", world["person"].upn,
    ]  # fmt: skip
    with pytest.raises(CommandError, match="needs a reason"):
        call_command(*undo_, "--apply")
    call_command(*undo_, "--reason", "eksitus", "--apply", stdout=io.StringIO())
    assert categories(world, 4) == [(Category.ARCHIVE_UNLINKED, "ARCHIVE_PAGE_GUID")]


def test_the_command_needs_an_active_person(world, tmp_path):
    with pytest.raises(CommandError, match="no active user"):
        call_command("lovable_inventory", "decide", "--undo", "x", "--actor", "keegi@example.test")


# ---------------------------------------------------------------------------
# What these Teemad never bring a lawyer
# ---------------------------------------------------------------------------


@pytest.fixture
def added(db, settings, tmp_path):
    """Only the decided Teemad, created and enrolled, owned by an active lawyer:
    whatever a page or a worker finds for them can only be about these."""
    settings.LOVABLE_PILOT_ENABLED = True
    settings.REAL_DATA_ALLOWED = True
    lawyer = factories.UserFactory(display_name="Mari Näidis")
    archive_page(4)
    world = {"document": reading(_source()), "person": lawyer}
    record(world, [item(nr) for nr in FREE], tmp_path)
    package = package_of(world, people={"Mari": "Mari Näidis"}).package
    apply_package(package)
    enrol(package, 3)
    created = Matter.objects.filter(lovable_sync_state__cohort=DECIDED_HISTORY_COHORT)
    assert created.count() == 3 and {m.owner for m in created} == {lawyer}
    return {"lawyer": lawyer, "matters": created}


def test_adding_them_notifies_nobody(added):
    from app.notifications.deadlines import reconcile_deadline_notifications
    from app.notifications.inbox import inbox_count
    from app.notifications.services import reconcile_commencement_reminders

    # Every day around topic 3's opinion deadline, step day and commencement.
    for day in range(1, 20):
        today = dt.date(2027, 1, day)
        reconcile_commencement_reminders(today)
        reconcile_deadline_notifications(today)
        assert inbox_count(added["lawyer"], today) == 0
    about_a_teema = [
        model
        for model in apps.get_app_config("notifications").get_models()
        if any(f.name == "matter" for f in model._meta.get_fields())
    ]
    assert about_a_teema
    assert {m.__name__: m._base_manager.count() for m in about_a_teema} == {
        m.__name__: 0 for m in about_a_teema
    }
    assert mail.outbox == []


def test_adding_them_creates_no_deadline(added):
    from app.intelligence.models import MatterEffectiveDate, MatterImportantDate
    from app.matters import work_items
    from app.matters.models import MatterResponseDeadline

    for model in (MatterResponseDeadline, MatterEffectiveDate, MatterImportantDate):
        assert not model._base_manager.filter(matter__in=added["matters"]).exists(), model
    assert not added["matters"].filter(response_deadline__isnull=False).exists()
    assert not work_items.outstanding_response_deadlines(added["lawyer"]).exists()
    assert not work_items.response_obligations(added["lawyer"]).exists()


def test_adding_them_creates_no_follow_up_or_next_step(added):
    from app.matters import work_items
    from app.workflow.models import NextAction, OpinionFollowUp

    assert not NextAction._base_manager.exists()
    assert not OpinionFollowUp._base_manager.exists()
    assert not work_items.full_matters(added["lawyer"]).exists()
    assert not work_items.matters_without_action(added["lawyer"]).exists()
    assert work_items.work_items(added["lawyer"], today=dt.date(2027, 1, 15)) == []


def test_adding_them_marks_no_new_topic(added):
    """Osakond's changes count neither a new Teema nor a change by anybody."""
    from app.audit.models import ChangeEvent
    from app.matters import department_changes

    events = ChangeEvent.objects.filter(matter__in=added["matters"])
    assert events.filter(event_type="MATTER_CREATED").count() == 3  # the audit trail says it
    assert not department_changes._person_acts(events).exists()
    page = department_changes.build_changes(added["lawyer"], today=timezone.localdate())
    counted = {k.key: k.value for k in page.kpis if k.key in ("matters", "events", "new")}
    assert counted == {"matters": 0, "events": 0, "new": 0}


def test_adding_them_runs_no_ai_helper_and_pays_for_nothing(added, monkeypatch):
    from app.ai_helpers import runner, switches, valdkond
    from app.ai_helpers.enums import Helper
    from app.ai_helpers.models import HelperSwitch
    from app.ai_usage.models import AiAttempt, AiOperation
    from app.register_watch import ai_call

    def paid(*args: Any, **kwargs: Any) -> None:
        pytest.fail("a paid call")

    # Adding them asked nothing by itself, and the night after finds nothing to ask.
    assert not AiOperation.objects.exists()
    monkeypatch.setattr(ai_call, "call_items", paid)
    monkeypatch.setattr(ai_call, "make_client", paid)
    runner._load()
    HelperSwitch.objects.filter(helper__in=runner.NIGHTLY).update(enabled=True, batch_size=20)
    results = runner.run(nightly=True)
    assert [r.helper for r in results] == list(runner.NIGHTLY)
    assert {r.helper: (r.considered, r.sent, r.failed) for r in results} == dict.fromkeys(
        runner.NIGHTLY, (0, 0, 0)
    )
    assert not AiOperation.objects.exists() and not AiAttempt.objects.exists()

    # The check can fail: an open Teema like them would have been asked about.
    opened = factories.MatterFactory(title="Avatud näidisteema", owner=added["lawyer"])
    asked = switches.switch_for(Helper.VALDKOND)
    assert list(valdkond.eligible(asked)) == [opened]


def test_the_new_cohorts_states_and_records_name_it(added):
    ids = set(added["matters"].values_list("pk", flat=True))
    assert LovableSyncState.objects.filter(matter__in=ids).count() == 3
    assert set(
        EvidencePilotRecord.objects.filter(matter__in=ids).values_list("pilot", flat=True)
    ) == {DECIDED_HISTORY_COHORT}

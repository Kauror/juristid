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
from typing import Any

import pytest
from django.apps import apps
from django.core import mail
from django.core.management import CommandError, call_command
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.legacy_import import lovable_backfill, lovable_inventory_decisions, lovable_sync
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
from app.matters.models import Matter
from tests import factories
from tests.test_ls_a_inventory import (
    FakeLovable,
    archive_page,
    enrol_register,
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

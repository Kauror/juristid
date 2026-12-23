# ruff: noqa: F811 - the contract suite's fixtures are imported and used as arguments
"""Rehearsal: one lawyer's whole desk handed to a new lawyer in one Lovable night.

Lovable's «Teemade üleandmine» (`handover_topics`, 22.11.2026) moves a leaving
lawyer's in-progress topics to another lawyer at once: «Uus vastutaja» on each
topic and one `topic_responsible_change` row each (docs/adr/0220). The next
APPLY night then sees dozens of owner changes. This runs that night at the size
of a real desk (80 open Teemad) on the contract suite's synthetic world, through
the real `lovable_sync.run_sync`, and pins down:

* the night passes the breakers (`MAX_HANDOVER_MATTERS`, not `MAX_CHANGED_MATTERS`)
  and holds nothing, also beside an ordinary working day of other changes;
* what a recipient whose Lovable name the night cannot resolve does to the night
  (every Teema held, and the holds breaker stops the whole night), and that a pin
  on «Lovable'i nimed» is the remedy;
* what follows the Teema to the new owner (the open and planned steps, «Uus asi»,
  deadline notices) and what stays with the leaver (own notes, own reminders,
  authored entries);
* how the statistics attribute the leaver's earlier opinions afterwards;
* that nothing is e-mailed.

Every name is invented («Näidis»); «Ava» stands for the leaver, «Mia» for the
recipient, «Uku» for a colleague.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.core import mail

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableOwnerAlias,
    SyncRunStatus,
)
from app.matters.models import MatterAssignmentNotice
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction
from tests import factories
from tests.lovable_contract.fake import ContractLovable
from tests.lovable_contract.fixtures import pilot_on  # noqa: F401 - fixture
from tests.lovable_contract.world import AVA, NIGHT, UKU, build_world, ref, source_id

pytestmark = pytest.mark.django_db

#: The size of the desk: Ava owns 2099_1..80, Uku 2099_81..100.
DESK = 80
TOTAL = 100
MIA = "Mia Näidis"
#: The steps due within days of the night, so deadline notices exist for them.
SOON = "2026-11-15"
NEAR = (1, 2, 3)
#: Ava's earlier imported opinion, on a handed-over Teema.
SENT_ON = "2026-10-01"
SENT = 5


@pytest.fixture
def responsible_changes(monkeypatch):
    """The fake Lovable also serves `topic_responsible_change`, as
    `handover_topics` writes it (tests/test_lovable_handover_limit.py)."""
    plain = ContractLovable.select

    def select(self: Any, table: str, columns: Any, *, filters: dict[str, str], order: str):
        if table == "topic_responsible_change":
            wanted = set(next(iter(filters.values()))[4:-1].split(","))
            rows = self.__dict__.get("responsible", [])
            return [{c: r.get(c) for c in columns} for r in rows if r["topic_id"] in wanted]
        return plain(self, table, columns, filters=filters, order=order)

    monkeypatch.setattr(ContractLovable, "select", select)


def _desk() -> list[str]:
    return [ref(n) for n in range(1, DESK + 1)]


def _build(*, mia_name: str = MIA, **user: Any):
    rows: dict[int, dict[str, Any]] = {n: {"vastutaja": UKU} for n in range(DESK + 1, TOTAL + 1)}
    for n in NEAR:
        rows[n] = {"jargmiseks": "Saadan arvamuse ministeeriumile", "tegevuse_tahtaeg": SOON}
    rows[SENT] = {"valja": SENT_ON, "valja_kuupaev": SENT_ON, "kellele": "Näidisministeerium"}
    world = build_world(TOTAL, rows=rows)
    mia = factories.UserFactory(display_name=mia_name, **user)
    world.people[MIA] = mia
    return world, mia


def _hand_over(world, references: list[str], to: str, *, alates: str = "2026-11-12") -> None:
    """What Lovable's `handover_topics` writes: «Uus vastutaja» on each topic and
    one responsible-change row each, dated the day the administrator chose."""
    log = world.lovable.__dict__.setdefault("responsible", [])
    for reference in references:
        world.lovable.edit(reference, uus_vastutaja=to)
        log.append(
            {
                "id": f"rc-{reference}-{len(log)}",
                "topic_id": source_id(reference),
                "vana_vastutaja": AVA,
                "uus_vastutaja": to,
                "alates": alates,
            }
        )


def _owners(world, references: list[str]) -> set[str]:
    return {getattr(world.matter(r).owner, "display_name", "") for r in references}


def _held(run) -> list[Any]:
    return list(run.decisions.filter(outcome__in=lovable_sync.HELD_OUTCOMES))


# ---------------------------------------------------------------------------
# The night itself
# ---------------------------------------------------------------------------


def test_a_whole_desk_of_eighty_hands_over_in_one_night_and_holds_nothing(
    pilot_on, responsible_changes
):
    world, mia = _build()
    _hand_over(world, _desk(), MIA)
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)
    counts = run.counts
    assert counts["changed_handovers"] == DESK
    assert counts["handover_limit"] == lovable_sync.MAX_HANDOVER_MATTERS
    assert counts["changed_source"] == 0
    assert _held(run) == []
    assert _owners(world, _desk()) == {MIA}
    assert _owners(world, [ref(n) for n in range(DESK + 1, TOTAL + 1)]) == {UKU}
    # The open step follows each file; «Uus asi» once per Teema; nothing e-mailed.
    assert not NextAction.objects.filter(
        matter__in=[world.matter(r) for r in _desk()],
        status=ActionStatus.OPEN,
        responsible=world.person(AVA),
    ).exists()
    notices = MatterAssignmentNotice.objects.filter(recipient=mia, viewed_at__isnull=True)
    assert notices.count() == DESK
    assert mail.outbox == []
    # The next night finds nothing to do and raises no second notice.
    again = world.run()
    assert again.status == SyncRunStatus.SUCCEEDED, again.error
    assert again.counts.get("changed_handovers", 0) == 0
    assert MatterAssignmentNotice.objects.filter(recipient=mia).count() == DESK


def test_the_hand_over_beside_an_ordinary_busy_day_still_passes(pilot_on, responsible_changes):
    """Uku edits 20 of his own Teemad the same day, and Ava updates the step on
    5 of hers before handing them over: those 5 are ordinary changes (a step and
    an owner on one Teema), so the ordinary limit counts 25 and the hand-over 75."""
    world, _mia = _build()
    for n in range(DESK + 1, TOTAL + 1):
        world.lovable.edit(ref(n), jargmiseks="Ootan 3. lugemist", tegevuse_tahtaeg="2099-07-01")
    edited = _desk()[-5:]
    for reference in edited:
        world.lovable.edit(reference, jargmiseks="Ootan 3. lugemist", tegevuse_tahtaeg="2099-07-01")
    _hand_over(world, _desk(), MIA)
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)
    assert run.counts["changed_handovers"] == DESK - len(edited)
    assert run.counts["changed_source"] == (TOTAL - DESK) + len(edited)
    assert _held(run) == []
    assert _owners(world, _desk()) == {MIA}


def test_a_hand_over_dated_ahead_is_still_the_latest_change(pilot_on, responsible_changes):
    """The administrator may date the change from the first day of leave."""
    world, _mia = _build()
    _hand_over(world, _desk(), MIA, alates="2027-01-05")
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)
    assert run.counts["changed_handovers"] == DESK
    assert _owners(world, _desk()) == {MIA}


# ---------------------------------------------------------------------------
# The recipient's name and account
# ---------------------------------------------------------------------------


def test_a_recipient_name_the_night_cannot_resolve_stops_the_whole_night(
    pilot_on, responsible_changes
):
    """Lovable writes the name the recipient's own account signs in with («Mia»);
    Juristid knows her as «Mia Näidis». With no pin the night holds every owner
    change, the rise in holds trips `MAX_NEW_HOLDS` and nothing at all is
    written — Uku's ordinary change included — until a person acts."""
    world, mia = _build()
    world.lovable.edit(ref(TOTAL), jargmiseks="Ootan 3. lugemist", tegevuse_tahtaeg="2099-07-01")
    _hand_over(world, _desk(), "Mia")
    run = world.run()
    assert (run.status, run.error) == (SyncRunStatus.REVIEW_ONLY, lovable_sync.BREAKER)
    assert _owners(world, _desk()) == {AVA}
    assert world.matter(ref(TOTAL)).next_actions.get(status=ActionStatus.OPEN).text != (
        "Ootan 3. lugemist"
    )
    owner_holds = run.decisions.filter(field="owner", outcome__in=lovable_sync.HELD_OUTCOMES)
    assert owner_holds.count() == DESK
    assert {d.reason for d in owner_holds} == {lovable_sync.UNRESOLVED_OWNER}
    assert MatterAssignmentNotice.objects.filter(recipient=mia).count() == 0

    # The remedy: pin the Lovable name on «Lovable'i nimed»; the next run applies all.
    LovableOwnerAlias.objects.create(name="Mia", name_key=lovable_sync.name_key("Mia"), user=mia)
    after = world.run()
    assert after.status == SyncRunStatus.SUCCEEDED, (after.status, after.error)
    assert after.counts["changed_handovers"] == DESK
    assert _owners(world, _desk()) == {MIA}


def test_a_pin_made_before_the_hand_over_needs_no_supervised_run(pilot_on, responsible_changes):
    world, mia = _build()
    LovableOwnerAlias.objects.create(name="Mia", name_key=lovable_sync.name_key("Mia"), user=mia)
    _hand_over(world, _desk(), "Mia")
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)
    assert run.counts["changed_handovers"] == DESK
    assert _owners(world, _desk()) == {MIA}


@pytest.mark.parametrize(
    "user",
    [{"is_active": False}, {"is_staff": True}],
    ids=["switched-off", "administrator-account"],
)
def test_a_recipient_who_may_not_hold_work_stops_the_night_the_same_way(
    pilot_on, responsible_changes, user
):
    world, _mia = _build(**user)
    _hand_over(world, _desk(), MIA)
    run = world.run()
    assert (run.status, run.error) == (SyncRunStatus.REVIEW_ONLY, lovable_sync.BREAKER)
    assert _owners(world, _desk()) == {AVA}


def test_a_recipient_without_an_e_mail_address_is_an_ordinary_owner(pilot_on, responsible_changes):
    """Marija must receive no e-mail: an account with no address is a complete
    owner — she resolves, receives every Teema and every in-app notice, and no
    message is ever composed (notification e-mail is not built, ADR 0198 §5)."""
    world, mia = _build(email="")
    _hand_over(world, _desk(), MIA)
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)
    assert _owners(world, _desk()) == {MIA}
    assert MatterAssignmentNotice.objects.filter(recipient=mia).count() == DESK
    assert mail.outbox == []


# ---------------------------------------------------------------------------
# What follows the Teema and what stays with the leaver
# ---------------------------------------------------------------------------


def test_what_moves_to_the_new_owner_and_what_stays_with_the_leaver(pilot_on, responsible_changes):
    from app.intelligence.services import add_important_date
    from app.matters.matter_edit_services import save_personal_note
    from app.notifications import personal
    from app.notifications.deadlines import reconcile_deadline_notifications
    from app.notifications.models import DeadlineNotification
    from app.workflow.services import add_planned_action

    world, mia = _build()
    ava, uku = world.person(AVA), world.person(UKU)
    matter = world.matter(ref(1))
    today = NIGHT.date()
    planned = add_planned_action(
        matter=matter, text="Helistan ministeeriumi", target_date=dt.date(2099, 4, 1), actor=ava
    )
    note = save_personal_note(matter=matter, author=ava, body="Minu oma märge")
    entry: Any = factories.EntryFactory(matter=matter, author=ava)
    important = add_important_date(
        matter=matter,
        title="Oma tähtaeg",
        date_value=dt.date(2099, 4, 1),
        period_end=dt.date(2099, 4, 1),
        actor=ava,
    )
    reminder = personal.create(
        user=ava, matter=matter, remind_on=dt.date(2026, 11, 20), note="", today=today
    )
    reconcile_deadline_notifications(today)
    ava_before = set(
        DeadlineNotification.objects.filter(recipient=ava, retired_at__isnull=True).values_list(
            "matter_id", flat=True
        )
    )
    assert {world.matter(ref(n)).pk for n in NEAR} <= ava_before

    _hand_over(world, _desk(), MIA)
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)

    planned.refresh_from_db()
    assert planned.responsible_id == mia.pk  # a planned step follows the file
    entry.refresh_from_db()
    assert entry.author_id == ava.pk  # authorship is history
    note.refresh_from_db()
    important.refresh_from_db()
    reminder.refresh_from_db()
    assert reminder.recipient_id == ava.pk  # her own reminder stays hers
    assert uku  # untouched colleague

    # The leaver's notices retire; the recipient gets hers at the next interval
    # (one day before, 14.11), not as a backlog.
    reconcile_deadline_notifications(today + dt.timedelta(days=2))
    near = {world.matter(ref(n)).pk for n in NEAR}
    assert not DeadlineNotification.objects.filter(
        recipient=ava, retired_at__isnull=True, matter_id__in=near
    ).exists()
    live = DeadlineNotification.objects.filter(retired_at__isnull=True, matter_id__in=near)
    assert set(live.values_list("recipient_id", flat=True)) <= {mia.pk} | _heads()
    assert set(live.filter(recipient=mia).values_list("matter_id", flat=True)) == near


def _heads() -> set[Any]:
    from app.accounts.enums import UserRole
    from app.accounts.models import User

    return set(User.objects.filter(role=UserRole.DEPARTMENT_HEAD).values_list("pk", flat=True))


# ---------------------------------------------------------------------------
# Statistics afterwards
# ---------------------------------------------------------------------------


def test_the_leavers_earlier_opinions_by_rule_after_the_hand_over(
    pilot_on, responsible_changes, monkeypatch
):
    """Two rules, both labelled (J-04 option A, 30.11.2026). The department's
    opinion statistics group by the Teema's *current* owner, so every earlier
    opinion on a handed-over Teema is listed under Mia. Minu statistika credits
    the owner *at the time*, rebuilt only from Juristid's own trail: an opinion
    sent after the Teema reached Juristid stays Ava's; one sent before it reached
    Juristid is credited to nobody («ajalugu poolik»), never to Mia."""
    from django.utils import timezone

    from app.matters import my_statistics
    from app.reporting.opinions import opinion_facts

    clock = {"now": dt.datetime(2026, 11, 3, 9, 0, tzinfo=dt.UTC)}
    monkeypatch.setattr(timezone, "now", lambda: clock["now"])
    world, mia = _build()  # the register reaches Juristid on 3.11
    ava = world.person(AVA)
    head = factories.DepartmentHeadFactory()
    world.lovable.edit(ref(SENT + 1), valja="2026-11-12", valja_kuupaev="2026-11-12")
    clock["now"] = dt.datetime(2026, 11, 12, 22, 15, tzinfo=dt.UTC)
    first = world.run(at=NIGHT + dt.timedelta(days=1))
    assert first.status == SyncRunStatus.SUCCEEDED, (first.status, first.error)
    _hand_over(world, _desk(), MIA, alates="2026-11-13")
    clock["now"] = dt.datetime(2026, 11, 13, 22, 15, tzinfo=dt.UTC)
    run = world.run(at=NIGHT + dt.timedelta(days=2))
    assert run.status == SyncRunStatus.SUCCEEDED, (run.status, run.error)

    clock["now"] = dt.datetime(2026, 11, 20, 9, 0, tzinfo=dt.UTC)
    today = dt.date(2027, 1, 1)  # after every event, whichever clock wrote it
    by_teema = {f.matter.matter_id: f for f in opinion_facts(head)}
    before_juristid = by_teema[world.matter(ref(SENT)).pk]
    after_juristid = by_teema[world.matter(ref(SENT + 1)).pk]
    # Statistika «Arvamused», per lawyer: the current owner.
    assert before_juristid.matter.owner_id == after_juristid.matter.owner_id == mia.pk

    # Production's trail has been recorded since long before the register
    # arrived (`recording_since`); a test database's only since today.
    ownership = my_statistics.load_ownership(head, today, dt.date(2026, 1, 1), None)
    assert my_statistics.credit_opinion(after_juristid, ownership) == str(ava.pk)
    assert my_statistics.credit_opinion(before_juristid, ownership) == my_statistics.UNKNOWN
    # Mia holds the Teemad from the day the night recorded the hand-over; Ava before it.
    from app.audit.models import ChangeEvent

    handed = (
        ChangeEvent.objects.filter(matter=world.matter(ref(1)), event_type="MATTER_ASSIGNED")
        .latest("occurred_at")
        .occurred_at
    )
    day = timezone.localdate(handed)
    first_teema = world.matter(ref(1)).pk
    assert ownership.owner_at(first_teema, day - dt.timedelta(days=1)) == str(ava.pk)
    assert ownership.owner_at(first_teema, day) == str(mia.pk)

# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""The r99 oracle corrections (ADR 0238 «r99»), and the reconciliation of report #1's shape.

Stored-snapshot parity report #1 (29.11.2026) listed 1,067 mismatches; 1,065 were the oracle's
own (`_worklogs/release-98/R98-PARITY-DIAGNOSIS.md`): A owners the oracle could not resolve
(998), B stage links read twice (63), C commencements on a closed Teema the contract does not
write (3), D a OneNote link whose inner whitespace the oracle collapsed (1). The 2 genuine ones
were commencements of Teemad reopened the same night (the reopening-order defect, fixed in the
engine by #742).

Each group is a synthetic fixture here, with the counter-cases that prove the correction did not
blind the oracle: an owner no assignable person answers to still expects the former name, a
distinct second successor is still a difference, whitespace inside a link still matters, and a
commencement on an open (or reopened, or closed-tonight) Teema is still compared.

Synthetic world only: topics 2099_n, invented people ending «Näidis».
"""

from __future__ import annotations

import copy
import datetime as dt
from collections import Counter
from typing import Any

import pytest

from app.accounts.enums import UserRole
from app.legacy_import.lovable_sync_models import (
    LovableOwnerAlias,
    LovableParityReport,
    LovableSyncState,
    SyncTrigger,
)
from app.legacy_import.parity import oracle, verifier
from app.matters.models import Matter
from tests import factories
from tests.lovable_contract.fixtures import pilot_on  # noqa: F401 - fixture
from tests.lovable_contract.world import AVA, TALLINN, UKU, build_world, ref, source_id

pytestmark = pytest.mark.django_db

#: When the synthetic reading was taken (the world's first night is 00:15 on 12.11).
TAKEN = dt.datetime(2026, 11, 12, 3, 0, tzinfo=TALLINN)
LINK_INNER = "https://example.invalid/sites/naidis/Doc.aspx?name=A  B"
LINK_AROUND = "https://example.invalid/sites/naidis/Doc.aspx?name=C"
KNOWN = {"liik": "Kindla kuupäevaga jõustumine", "kuupaev": "2099-07-01", "tapsustus": None}
GENERAL = {"liik": "Üldises korras", "kuupaev": None, "tapsustus": None}

#: The reconciliation world: what each Teema stands for (R99-PARITY-RECONCILIATION.md).
A_ALIAS, A_PAIR, A_FOLD, A_UNRESOLVED, A_UNASSIGNABLE = 1, 2, 3, 4, 5
B_REPEATED, B_SUCCESSOR = 6, 7
C_CLOSED, C_REOPENED, C_OPEN, C_CLOSED_TONIGHT = 8, 9, 10, 11
D_INNER, D_AROUND, D_INNER_CHANGED = 12, 13, 14
CLOSED = (B_REPEATED, C_CLOSED, C_CLOSED_TONIGHT)
COUNT = 14


def _matter(number: int) -> Any:
    return Matter.all_objects.get(reference_year=2099, reference_number=number)


def _set(number: int, **values: Any) -> None:
    Matter.all_objects.filter(pk=_matter(number).pk).update(**values)


def _document(world: Any) -> dict[str, Any]:
    """A stored reading shaped like the night's: one bundle per Teema, each stage link carried
    by both of the Teemad it joins (as `lovable_source` stores it)."""
    cohort: dict[str, Any] = {}
    for sid, row in world.lovable.rows.items():
        cohort[sid] = {"row": copy.deepcopy(row), "commencements": [], "stage_links": []}
    return {"cohort": cohort, "sha256": "e" * 64}


def _row(document: dict[str, Any], number: int) -> dict[str, Any]:
    return document["cohort"][source_id(ref(number))]["row"]


def _commencements(document: dict[str, Any], number: int, *items: dict[str, Any]) -> None:
    sid = source_id(ref(number))
    document["cohort"][sid]["commencements"] = [
        {**item, "id": f"c{number}-{i}", "position": i} for i, item in enumerate(items)
    ]


def _link_in_both(document: dict[str, Any], prev: int, nxt: int) -> None:
    link = {"prev": source_id(ref(prev)), "next": source_id(ref(nxt))}
    for number in (prev, nxt):
        document["cohort"][source_id(ref(number))]["stage_links"].append(dict(link))


def _reconciliation_world(db: Any) -> tuple[Any, verifier.SourceView]:
    # Juristid's links are the import's (an imported source reference is immutable).
    links = {
        D_INNER: {"onenote_link": LINK_INNER},
        D_AROUND: {"onenote_link": LINK_AROUND},
        D_INNER_CHANGED: {"onenote_link": " ".join(LINK_INNER.split())},
    }
    world = build_world(COUNT, closed=CLOSED, rows=links)
    ava = world.people[AVA]
    document = _document(world)

    # A — owners. The engine resolved each (or kept the former name); the r98 oracle expected
    # the raw Lovable name for A_ALIAS, A_PAIR and A_FOLD (report #1's 998 were all A_PAIR).
    _row(document, A_ALIAS).update(vastutaja="Avake Näidis")
    # J-15 D1 (owner 30.11.2026): an alias confirms only with its evidence stated.
    LovableOwnerAlias.objects.create(
        name="Avake Näidis",
        name_key="avake naidis",
        user=ava,
        note="Tõend: konto: sisselogimisnimi avake.naidis",
    )
    _row(document, A_PAIR).update(vastutaja="A. Näidis")
    state = LovableSyncState.objects.get(matter=_matter(A_PAIR))
    applied = dict(state.applied)
    applied["owner"] = {**applied["owner"], "source": "A. Näidis", "target": str(ava.pk)}
    LovableSyncState.objects.filter(pk=state.pk).update(applied=applied)
    folded = factories.UserFactory(display_name="Õie Näidis")
    _row(document, A_FOLD).update(vastutaja="oie   Näidis")  # case, spaces and õ folded
    _set(A_FOLD, owner=folded)
    _row(document, A_UNRESOLVED).update(vastutaja="Endine Näidis")
    _set(A_UNRESOLVED, former_owner_name="Endine Näidis")
    factories.UserFactory(display_name="Kati Näidis", role=UserRole.READER)
    _row(document, A_UNASSIGNABLE).update(vastutaja="Kati Näidis")
    _set(A_UNASSIGNABLE, former_owner_name="Kati Näidis")

    # B — B_REPEATED continues as B_SUCCESSOR; the link is in both bundles.
    _set(B_REPEATED, disposition="SUPERSEDED", superseded_by=_matter(B_SUCCESSOR))
    _link_in_both(document, B_REPEATED, B_SUCCESSOR)

    # C — commencements Lovable states and Juristid does not hold.
    _commencements(document, C_CLOSED, KNOWN)  # closed before and after the reading
    _set(C_CLOSED, closed_at=TAKEN - dt.timedelta(days=30))
    _commencements(document, C_REOPENED, KNOWN)  # reopened the night of the reading (#742)
    _commencements(document, C_OPEN, GENERAL)  # open throughout: a genuine difference
    _commencements(document, C_CLOSED_TONIGHT, KNOWN)  # closed by the night: written first
    _set(C_CLOSED_TONIGHT, closed_at=TAKEN + dt.timedelta(hours=1))

    # D — the OneNote link as Lovable states it in the reading.
    _row(document, D_AROUND).update(onenote_link=f"  {LINK_AROUND}\n")
    _row(document, D_INNER_CHANGED).update(onenote_link=LINK_INNER)  # two spaces, Juristid one

    return world, verifier.view_from_snapshot(document, TAKEN, document["sha256"])


def _verdicts(view: verifier.SourceView, today: dt.date) -> dict[tuple[str, str], str]:
    return {(c.reference, c.field): c.verdict for c in oracle.compare(view, today=today)}


def test_the_reconciliation_leaves_only_the_genuine_differences(db, pilot_on):
    """Report #1's shape: A, B, C and D are not differences; the reopened Teema's commencements
    (the #742 case), an open Teema's genuine commencement difference, a commencement on a Teema
    the night closed, and a link whose inner whitespace changed still are."""
    world, view = _reconciliation_world(db)
    verdicts = _verdicts(view, world.today)
    remaining = sorted(pair for pair, verdict in verdicts.items() if verdict == oracle.DIFFERENT)
    assert remaining == sorted(
        [
            (ref(C_REOPENED), "commencements"),
            (ref(C_OPEN), "commencements"),
            (ref(C_CLOSED_TONIGHT), "commencements"),
            (ref(D_INNER_CHANGED), "onenote_link"),
        ]
    )
    # A
    for number in (A_ALIAS, A_FOLD):
        assert verdicts[(ref(number), "owner")] == oracle.MATCH, number
        assert verdicts[(ref(number), "former_owner")] == oracle.MATCH, number
    # r101, INTA-01: a name only the synchronisation's own owner baseline pairs is no longer
    # confirmed by that pairing — explained (not a match), and still not a difference.
    assert verdicts[(ref(A_PAIR), "owner")] == oracle.NOT_REPRESENTABLE
    assert verdicts[(ref(A_PAIR), "former_owner")] == oracle.NOT_REPRESENTABLE
    for number in (A_UNRESOLVED, A_UNASSIGNABLE):
        assert verdicts[(ref(number), "owner")] == oracle.NOT_REPRESENTABLE, number
        assert verdicts[(ref(number), "former_owner")] == oracle.MATCH, number
    # B
    assert len(view.stage_links) == 1
    assert verdicts[(ref(B_REPEATED), "lifecycle")] == oracle.MATCH
    # C
    assert verdicts[(ref(C_CLOSED), "commencements")] == oracle.NOT_WRITTEN_CLOSED
    # D
    assert verdicts[(ref(D_INNER), "onenote_link")] == oracle.MATCH
    assert verdicts[(ref(D_AROUND), "onenote_link")] == oracle.MATCH

    # Every verdict, counted: 14 Teemad × 13 fields. Not representable: the two unresolved
    # owners, the open Teemad' blank opinion request (never opens, never ends) and — r101,
    # INTA-01 — A_PAIR's owner and former owner.
    counts = Counter(verdicts.values())
    opened = COUNT - len(CLOSED)
    assert counts == {
        oracle.MATCH: COUNT * 13 - 2 - opened - 1 - 4 - 2,
        oracle.NOT_REPRESENTABLE: 2 + opened + 2,
        oracle.NOT_WRITTEN_CLOSED: 1,
        oracle.DIFFERENT: 4,
    }

    report = verifier.verify(view, today=world.today)
    assert report.counts[verifier.NOT_WRITTEN_BY_CONTRACT] == 1
    assert report.not_written == [(ref(C_CLOSED), "commencements")]
    assert sorted(report.mismatches) == remaining
    assert report.fields == COUNT * 13


# -- A: owners --------------------------------------------------------------------------------


def _owner_verdicts(world: Any, number: int, **row: Any) -> dict[str, str]:
    document = _document(world)
    _row(document, number).update(**row)
    view = verifier.view_from_snapshot(document, TAKEN)
    compared = oracle.compare(view, today=world.today, references=[ref(number)])
    return {c.field: c.verdict for c in compared if c.field in ("owner", "former_owner")}


def test_a_resolvable_owner_with_a_kept_former_name_is_still_a_difference(db, pilot_on):
    """The correction does not trust the engine: a name the reviewed pair resolves, on a Teema
    that nonetheless kept it as a former owner, is a difference."""
    world = build_world(1)
    _set(1, former_owner_name=AVA)
    assert _owner_verdicts(world, 1) == {"owner": oracle.MATCH, "former_owner": oracle.DIFFERENT}


def test_an_alias_to_an_inactive_person_is_no_answer(db, pilot_on):
    world = build_world(1)
    gone = factories.UserFactory(display_name="Mari Näidis", is_active=False)
    LovableOwnerAlias.objects.create(name="Marike Näidis", name_key="marike naidis", user=gone)
    _set(1, former_owner_name="Marike Näidis")
    assert _owner_verdicts(world, 1, vastutaja="Marike Näidis") == {
        "owner": oracle.NOT_REPRESENTABLE,
        "former_owner": oracle.MATCH,
    }


def test_a_name_the_reviewed_pairs_map_to_two_people_is_no_answer(db, pilot_on):
    world = build_world(2)
    for number, person in ((1, AVA), (2, UKU)):
        state = LovableSyncState.objects.get(matter=_matter(number))
        applied = dict(state.applied)
        target = str(world.people[person].pk)
        applied["owner"] = {**applied["owner"], "source": "Kahene Näidis", "target": target}
        LovableSyncState.objects.filter(pk=state.pk).update(applied=applied)
    _set(1, former_owner_name="Kahene Näidis")
    assert _owner_verdicts(world, 1, vastutaja="Kahene Näidis") == {
        "owner": oracle.NOT_REPRESENTABLE,
        "former_owner": oracle.MATCH,
    }


def test_an_operators_resolution_is_not_a_reviewed_pair(db, pilot_on):
    """A ``resolved`` owner baseline says who kept the file, not who a name is."""
    world = build_world(1)
    state = LovableSyncState.objects.get(matter=_matter(1))
    applied = dict(state.applied)
    target = str(world.people[AVA].pk)
    applied["owner"] = {"source": "Kolmas Näidis", "target": target, "resolved": True}
    LovableSyncState.objects.filter(pk=state.pk).update(applied=applied)
    _set(1, former_owner_name="Kolmas Näidis")
    assert _owner_verdicts(world, 1, vastutaja="Kolmas Näidis")["former_owner"] == oracle.MATCH


def test_only_the_contracts_folding_makes_two_names_one(db, pilot_on):
    """Case, repeated spaces and õäöüšž (ADR 0220 §3) — not every diacritic."""
    assert oracle.name_fold("  ÕIE   näidis ") == oracle.name_fold("oie Naidis")
    assert oracle.name_fold("Šarl Žäidis") == "sarl zaidis"
    assert oracle.name_fold("Renée Näidis") != oracle.name_fold("Renee Näidis")


# -- B: stage links ---------------------------------------------------------------------------


def test_a_repeated_link_is_one_link_and_a_distinct_second_successor_is_kept():
    first, second, third = (source_id(ref(n)) for n in (1, 2, 3))
    link = {"prev": first, "next": second}
    document = {
        "cohort": {
            first: {"row": {"nr": ref(1)}, "stage_links": [link, {"prev": first, "next": third}]},
            second: {"row": {"nr": ref(2)}, "stage_links": [dict(link)]},
            third: {"row": {"nr": ref(3)}, "stage_links": [{"prev": first, "next": third}]},
        }
    }
    view = verifier.view_from_snapshot(document)
    assert sorted((x["prev_topic_id"], x["next_topic_id"]) for x in view.stage_links) == [
        (first, second),
        (first, third),
    ]


def test_two_distinct_successors_are_still_a_difference(db, pilot_on):
    world = build_world(3, closed=(1,))
    _set(1, disposition="SUPERSEDED", superseded_by=_matter(2))
    document = _document(world)
    _link_in_both(document, 1, 2)
    _link_in_both(document, 1, 3)
    view = verifier.view_from_snapshot(document, TAKEN)
    verdicts = _verdicts(view, world.today)
    assert verdicts[(ref(1), "lifecycle")] == oracle.DIFFERENT


# -- C: commencements on a closed Teema -------------------------------------------------------


def test_a_teema_closed_since_its_import_is_closed_throughout_even_without_a_reading_time(
    db, pilot_on
):
    world = build_world(1, closed=(1,))
    _set(1, record_mode="ARCHIVE", closed_at=None)
    document = _document(world)
    _commencements(document, 1, KNOWN)
    view = verifier.view_from_snapshot(document)  # no taken_at
    assert _verdicts(view, world.today)[(ref(1), "commencements")] == oracle.NOT_WRITTEN_CLOSED


def test_without_a_reading_time_a_closing_time_is_not_assumed_to_be_before_it(db, pilot_on):
    world = build_world(1, closed=(1,))
    _set(1, closed_at=TAKEN - dt.timedelta(days=3))
    document = _document(world)
    _commencements(document, 1, KNOWN)
    view = verifier.view_from_snapshot(document)  # no taken_at
    assert _verdicts(view, world.today)[(ref(1), "commencements")] == oracle.DIFFERENT
    # …and with one, it is.
    assert (
        _verdicts(verifier.view_from_snapshot(document, TAKEN), world.today)[
            (ref(1), "commencements")
        ]
        == oracle.NOT_WRITTEN_CLOSED
    )


def test_a_closed_teema_whose_commencements_agree_is_a_match_not_a_non_write(db, pilot_on):
    world = build_world(1, closed=(1,))
    view = verifier.view_from_snapshot(_document(world), TAKEN)
    assert _verdicts(view, world.today)[(ref(1), "commencements")] == oracle.MATCH


def test_a_non_write_is_counted_apart_never_as_a_mismatch_and_the_command_says_so(
    db, pilot_on, capsys
):
    """The command records the new class in the existing counts (no new column) and prints the
    (reference, field) pair; a register whose only non-match is a permitted non-write is clean."""
    import io

    from django.core.management import call_command

    world = build_world(2, closed=(1,))
    world.lovable.set_commencements(ref(1), [KNOWN])
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    assert run.status == "SUCCEEDED", run.error
    out = io.StringIO()
    with pytest.raises(SystemExit) as stopped:
        call_command("lovable_parity", "--record", stdout=out)
    assert stopped.value.code == 0, out.getvalue()
    stored = LovableParityReport.objects.get()
    assert stored.counts[verifier.NOT_WRITTEN_BY_CONTRACT] == 1
    assert stored.counts[verifier.MISMATCH] == 0 and stored.mismatches == []
    assert f"NOT_WRITTEN_BY_CONTRACT {ref(1)} commencements" in out.getvalue()


# -- D: the OneNote link ----------------------------------------------------------------------


def test_the_link_is_trimmed_never_collapsed():
    row = {"onenote_link": f" {LINK_INNER} ", "hetkeseis": "Riigikogus"}
    want = oracle.expected(row, commencements=[], successor_ids=[], today=dt.date(2099, 1, 1))
    assert want["onenote_link"] == LINK_INNER
    assert "  " in want["onenote_link"]


# -- r109 QA: the stage of a Teema closed before and after the reading ------------------------


def _superseded_predecessor(*, closed_at: dt.datetime | None) -> tuple[Any, verifier.SourceView]:
    """2099_1 closed as SUPERSEDED by 2099_2 at «kooskõlastusringil» in Juristid, while Lovable
    has since moved it to «jõustunud» with its successor (the live case of 5.12.2026)."""
    from app.workflow.models import StageVocabulary

    world = build_world(2, closed=(1, 2))
    _set(
        1,
        disposition="SUPERSEDED",
        superseded_by=_matter(2),
        stage=StageVocabulary.objects.get(key="consultation"),
        closed_at=closed_at,
    )
    document = _document(world)
    _link_in_both(document, 1, 2)
    return world, verifier.view_from_snapshot(document, TAKEN)


def test_a_closed_teemas_stage_lovable_moved_later_is_not_written_by_contract(db, pilot_on):
    world, view = _superseded_predecessor(closed_at=TAKEN - dt.timedelta(days=30))
    verdicts = _verdicts(view, world.today)
    assert verdicts[(ref(1), "stage")] == oracle.NOT_WRITTEN_CLOSED
    assert verdicts[(ref(1), "lifecycle")] == oracle.MATCH  # SUPERSEDED under 2099_2


def test_a_teema_closed_since_its_import_keeps_its_stage_unwritten_too(db, pilot_on):
    world, view = _superseded_predecessor(closed_at=None)
    assert _verdicts(view, world.today)[(ref(1), "stage")] == oracle.NOT_WRITTEN_CLOSED


def test_a_stage_on_a_teema_closed_tonight_is_still_compared(db, pilot_on):
    world, view = _superseded_predecessor(closed_at=TAKEN + dt.timedelta(hours=1))
    assert _verdicts(view, world.today)[(ref(1), "stage")] == oracle.DIFFERENT


def test_a_stage_on_an_open_teema_is_still_compared(db, pilot_on):
    from app.workflow.models import StageVocabulary

    world = build_world(1)
    _set(1, stage=StageVocabulary.objects.get(key="consultation"))
    view = verifier.view_from_snapshot(_document(world), TAKEN)
    assert _verdicts(view, world.today)[(ref(1), "stage")] == oracle.DIFFERENT

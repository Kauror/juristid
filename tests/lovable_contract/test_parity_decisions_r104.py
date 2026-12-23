# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""The owner's parity decisions of 30.11.2026 (J-15 D1–D6, ADR 0238 «r104»).

Each decision is shown as the verdict before (r101, quoted in the test) and after, on synthetic
fixtures, beside the counter-case that proves the decision did not blind the oracle:

* D1 option A — only a pinned alias that states independent evidence, or an account, confirms
  who a Lovable owner name is; an alias with no evidence, like the engine's own pairing, stays
  UNVERIFIED (an explained difference, never MATCH).
* D2 — quotes and a closing «.» or «!» around «ei saatnud» are «ei saatnud»; other punctuation
  is still held.
* D3 option A — the older `hetkeseis` labels are the same stages: a fixed commencement at «ootan
  jõustumist» is compared (adopted: KNOWN_DATE).
* D4 — «Vastutaja puudub» names no one in `vastutaja` too: compared, and the engine keeps no
  former owner's name for it.
* D5 / D6 — a blank Lovable link while Juristid keeps one, and «lõpetatud» open in Juristid,
  stay MISMATCH in the verifier's words.

Synthetic world only: topics 2099_n, invented people ending «Näidis».
"""

from __future__ import annotations

import copy
import datetime as dt
from typing import Any

import pytest

from app.legacy_import import lovable_reading, lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableOwnerAlias,
    LovableSyncState,
    SyncRunStatus,
)
from app.legacy_import.parity import oracle, verifier
from app.matters.models import Matter
from tests import factories
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import AVA, TALLINN, UKU, build_world, ref, source_id

pytestmark = pytest.mark.django_db

TAKEN = dt.datetime(2026, 11, 12, 3, 0, tzinfo=TALLINN)
KNOWN = {"liik": "Kindla kuupäevaga jõustumine", "kuupaev": "2099-07-01", "tapsustus": None}
NO_OWNER = "Vastutaja puudub"
NICK = "A. Näidis"
#: «no one» with other case, spacing and a closing full stop.
NO_OWNER_SPACED = " vastutaja  PUUDUB. "
EVIDENCE = "Tõend: lovable: profiles — kasutaja «A. Näidis» e-post ava.naidis@example.invalid"


def _matter(n: int) -> Any:
    return Matter.all_objects.get(reference_year=2099, reference_number=n)


def _set(n: int, **values: Any) -> None:
    Matter.all_objects.filter(pk=_matter(n).pk).update(**values)


def _document(world: Any) -> dict[str, Any]:
    cohort = {
        sid: {"row": copy.deepcopy(row), "commencements": [], "stage_links": []}
        for sid, row in world.lovable.rows.items()
    }
    return {"cohort": cohort, "sha256": "f" * 64}


def _row(doc: dict[str, Any], n: int) -> dict[str, Any]:
    return doc["cohort"][source_id(ref(n))]["row"]


def _verdicts(world: Any, doc: dict[str, Any], n: int) -> dict[str, str]:
    view = verifier.view_from_snapshot(doc, TAKEN, doc["sha256"])
    return {
        c.field: c.verdict for c in oracle.compare(view, today=world.today, references=[ref(n)])
    }


def _report(world: Any, doc: dict[str, Any], n: int) -> verifier.Report:
    view = verifier.view_from_snapshot(doc, TAKEN, doc["sha256"])
    return verifier.verify(view, today=world.today, references=[ref(n)])


def _set_pair(n: int, source: str, target_pk: Any) -> None:
    state = LovableSyncState.objects.get(matter=_matter(n))
    applied = dict(state.applied)
    applied["owner"] = {**(applied.get("owner") or {}), "source": source, "target": str(target_pk)}
    LovableSyncState.objects.filter(pk=state.pk).update(applied=applied)


# -- D1: who an owner name is, from independent evidence only -----------------------------------


@pytest.mark.parametrize(
    "note",
    [
        "",
        "Marko ütles",  # no evidence stated
        "Tõend: sünk: applied owner baseline",  # the engine's own pairing is no evidence kind
        "Tõend: lovable:  ",  # a kind and no reference
        "Tõend: lovable: ab",  # too short to point at a record
    ],
)
def test_an_alias_without_independent_evidence_stays_unverified_never_a_match(db, pilot_on, note):
    """Before (r101): any pinned alias confirmed the name — owner and former owner MATCH. After
    (J-15 D1): an alias whose note states no independent evidence is UNVERIFIED: explained,
    never MATCH, and still no false difference."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja=NICK)
    LovableOwnerAlias.objects.create(
        name=NICK, name_key="a. naidis", user=world.people[AVA], note=note
    )
    assert oracle.alias_evidence(note) is None
    v = _verdicts(world, doc, 1)
    assert (v["owner"], v["former_owner"]) == (oracle.NOT_REPRESENTABLE, oracle.NOT_REPRESENTABLE)
    report = _report(world, doc, 1)
    assert (ref(1), "owner") in report.explained and (ref(1), "former_owner") in report.explained
    assert not report.mismatches


def test_an_alias_with_independent_evidence_confirms_the_name(db, pilot_on):
    """After (J-15 D1): the same alias with «Tõend: lovable: …» makes both comparisons MATCH."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja=NICK)
    LovableOwnerAlias.objects.create(
        name=NICK, name_key="a. naidis", user=world.people[AVA], note=EVIDENCE
    )
    assert oracle.alias_evidence(EVIDENCE) == ("lovable", EVIDENCE.split(": ", 2)[2])
    v = _verdicts(world, doc, 1)
    assert (v["owner"], v["former_owner"]) == (oracle.MATCH, oracle.MATCH)


def test_a_confirmed_alias_still_catches_a_wrong_owner(db, pilot_on):
    """Confirming does not blind: Juristid's owner is Uku, the evidence says Ava — MISMATCH."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja=NICK)
    LovableOwnerAlias.objects.create(
        name=NICK, name_key="a. naidis", user=world.people[AVA], note=EVIDENCE
    )
    _set(1, owner=world.people[UKU])
    assert _verdicts(world, doc, 1)["owner"] == oracle.DIFFERENT


def test_an_unverified_alias_naming_another_person_than_the_owner_is_a_difference(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja=NICK)
    LovableOwnerAlias.objects.create(name=NICK, name_key="a. naidis", user=world.people[AVA])
    _set(1, owner=world.people[UKU])
    assert _verdicts(world, doc, 1)["former_owner"] == oracle.DIFFERENT


def test_a_former_colleague_cannot_be_confirmed_by_an_alias_and_needs_none(db, pilot_on):
    """A name with no active account (a lawyer who left): the night keeps it as the former
    owner's name and the oracle compares that (MATCH); the owner is not representable. Pinning
    it is refused — it may not be pinned to someone else to turn the report green."""
    from app.core.errors import DomainError
    from app.legacy_import import sync_admin

    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja="Endine Jurist Näidis")
    _set(1, owner=None, former_owner_name="Endine Jurist Näidis")
    v = _verdicts(world, doc, 1)
    assert (v["owner"], v["former_owner"]) == (oracle.NOT_REPRESENTABLE, oracle.MATCH)
    left = factories.UserFactory(display_name="Endine Jurist Näidis", is_active=False)
    admin = factories.UserFactory()
    with pytest.raises(DomainError) as refused:
        sync_admin.pin_owner_name(admin, name="Endine Jurist Näidis", person=left)
    assert str(refused.value) == sync_admin.ALIAS_PERSON_REFUSED  # a person who may not hold work


# -- D2: quotes and a closing «.» or «!» around «ei saatnud» ----------------------------------


@pytest.mark.parametrize(
    "valja", ["Ei saatnud!", "«ei saatnud»", "„Ei saatnud“", '"ei saatnud."', "«EI SAATNUD!»"]
)
def test_quotes_and_a_closing_mark_around_ei_saatnud_are_ei_saatnud(valja):
    """Before (r101): held (EXPLAINED). After (J-15 D2): NOT_SENT, as the engine reads it."""
    today = dt.date(2026, 11, 30)
    assert oracle.sent_statement(valja, None, today=today) == ("NOT_SENT", None)
    engine, hold = lovable_sync.desired_outcome(
        {"sent": valja, "sent_date": None, "addressee": ""}, today=today
    )
    assert not hold and engine is not None and engine["outcome"] == "NOT_SENT"


@pytest.mark.parametrize("valja", ["ei saatnud?", "ei saatnud,", "!ei saatnud", "ei saatnud…"])
def test_other_punctuation_around_ei_saatnud_is_still_not_decided(valja):
    """Not part of the decision: still held, never a match (`KNOWN_DIVERGENCES`)."""
    assert oracle.sent_statement(valja, None, today=dt.date(2026, 11, 30)) == ("HELD", None)
    assert "opinion, other punctuation around «ei saatnud»" in oracle.KNOWN_DIVERGENCES


def test_a_quoted_ei_saatnud_is_compared_on_the_teema(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(valja="«Ei saatnud!»")
    # Juristid records nothing sent: a genuine difference now, no longer explained.
    assert _verdicts(world, doc, 1)["opinion_outcome"] == oracle.DIFFERENT


# -- D3: the older labels are the same stages -------------------------------------------------


def test_a_fixed_day_at_ootan_joustumist_is_a_known_commencement_and_compared(db, pilot_on):
    """Before (r101): NOT_REPRESENTABLE. After (J-15 D3 A): adopted, KNOWN_DATE — MATCH when
    Juristid holds the day as the law's own, DIFFERENT when it holds it as a plan."""
    from app.intelligence.models import MatterEffectiveDate, MatterImportantDate

    world = build_world(2)
    doc = _document(world)
    for n in (1, 2):
        _row(doc, n).update(hetkeseis="ootan jõustumist")
        doc["cohort"][source_id(ref(n))]["commencements"] = [{**KNOWN, "id": "c", "position": 0}]
        _set(n, stage=_matter(n).stage.__class__.objects.get(key="awaiting_entry"))
    MatterEffectiveDate.objects.create(
        matter=_matter(1),
        kind="KNOWN_DATE",
        status="ACTIVE",
        date_value=dt.date(2099, 7, 1),
        period_end=dt.date(2099, 7, 1),
    )
    MatterImportantDate.objects.create(
        matter=_matter(2),
        kind="PLANNED_COMMENCEMENT",
        title="Kavandatud jõustumine",
        status="ACTIVE",
        date_value=dt.date(2099, 7, 1),
        period_end=dt.date(2099, 7, 1),
    )
    one, two = _verdicts(world, doc, 1), _verdicts(world, doc, 2)
    assert one["commencements"] == oracle.MATCH and one["stage"] == oracle.MATCH
    assert two["commencements"] == oracle.DIFFERENT
    # The engine reads the same: adopted at that label.
    read = lovable_reading.commencement_reading(KNOWN, status="ootan jõustumist")
    assert read["kind"] == "KNOWN_DATE"


def test_a_fixed_day_at_an_unknown_label_is_still_not_compared(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(hetkeseis="ootel kuni sügiseni")
    doc["cohort"][source_id(ref(1))]["commencements"] = [{**KNOWN, "id": "c", "position": 0}]
    v = _verdicts(world, doc, 1)
    assert v["commencements"] == oracle.NOT_REPRESENTABLE
    assert v["stage"] == oracle.NOT_REPRESENTABLE


def test_an_older_label_at_a_different_stage_in_juristid_is_a_difference(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(hetkeseis="Eesti seisukoht")  # estonian_eu_position; Juristid: parliament
    assert _verdicts(world, doc, 1)["stage"] == oracle.DIFFERENT


# -- D4: «Vastutaja puudub» names no one in either column ---------------------------------------


def test_vastutaja_puudub_in_the_owner_column_is_compared_as_no_one(db, pilot_on):
    """Before (r101): former owner NOT_REPRESENTABLE. After (J-15 D4): no one — the former
    owner's name must be empty: MATCH when it is, a MISMATCH while the old night's
    «Vastutaja puudub» is still kept (until the corrected night rewrites it)."""
    world = build_world(2)
    doc = _document(world)
    for n in (1, 2):
        _row(doc, n).update(vastutaja=NO_OWNER, uus_vastutaja="")
    _set(1, owner=None, former_owner_name="")
    _set(2, owner=None, former_owner_name=NO_OWNER)
    assert _verdicts(world, doc, 1)["former_owner"] == oracle.MATCH
    assert _verdicts(world, doc, 2)["former_owner"] == oracle.DIFFERENT
    assert _verdicts(world, doc, 1)["owner"] == oracle.NOT_REPRESENTABLE


@pytest.mark.parametrize("column", ["vastutaja", "uus_vastutaja"])
def test_the_engine_reads_vastutaja_puudub_as_no_one_in_either_column(column):
    row = {"vastutaja": AVA, "uus_vastutaja": "", column: "Vastutaja puudub."}
    assert lovable_sync.operative_owner(row) == ""
    assert lovable_reading.operative_owner(row) == ""
    assert lovable_sync.operative_owner({"vastutaja": AVA, "uus_vastutaja": ""}) == AVA


def test_a_night_keeps_no_former_name_for_vastutaja_puudub_and_parity_agrees(db, pilot_on):
    """End to end: Lovable's owner cell becomes «Vastutaja puudub»; the night keeps no former
    owner's name, and the oracle finds no difference."""
    world = build_world(2)
    world.lovable.edit(ref(1), vastutaja=NO_OWNER)
    run = world.run()
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert world.matter(ref(1)).former_owner_name == ""
    assert oracle.differences(world.lovable, today=world.today) == []


# -- D5 / D6: genuine differences stay visible ------------------------------------------------


def test_d5_a_blank_lovable_link_while_juristid_keeps_one_stays_a_mismatch(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(onenote_link="")
    report = _report(world, doc, 1)
    assert (ref(1), "onenote_link") in report.mismatches and not report.clean


def test_d6_lopetatud_open_in_juristid_stays_a_mismatch(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(hetkeseis="lõpetatud")
    report = _report(world, doc, 1)
    assert (ref(1), "lifecycle") in report.mismatches and not report.clean


def test_the_decided_divergences_are_no_longer_listed_as_undecided():
    """D2/D3/D4 are decided: only their undecided remainders stay in `KNOWN_DIVERGENCES`."""
    assert "former owner, «Vastutaja puudub» as the owner" not in oracle.KNOWN_DIVERGENCES
    assert "opinion, punctuation around «ei saatnud»" not in oracle.KNOWN_DIVERGENCES
    assert "commencement, fixed day at a label outside the form" not in oracle.KNOWN_DIVERGENCES

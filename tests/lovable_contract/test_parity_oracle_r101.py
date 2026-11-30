# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""The r101 parity corrections (ADR 0238 «r101», audit r99 workstream J-15).

The audit's mutation tests (INTA M2, M3, M6, M7, M13) showed defects the oracle classified as
a match or an explained difference; each is turned round here into the verdict the contract
asks for, beside the counter-cases that prove the correction did not blind the oracle or make
it raise a false difference. CODE-04 (one unreadable row ended the run) and CODE-05 (five
readings the oracle and the engine read differently) are settled case by case: where the
contract decides, oracle and engine are run side by side and agree; where it does not, the
oracle states the value as not compared (`KNOWN_DIVERGENCES`) and never as a match.

Stored and fresh synthetic readings both, including a source change during a fresh
verification. Synthetic world only: topics 2099_n, invented people ending «Näidis».
"""

from __future__ import annotations

import copy
import datetime as dt
import io
from typing import Any

import pytest
from django.core.management import call_command

from app.legacy_import import lovable_diagnostics, lovable_sync, parity_fresh
from app.legacy_import.lovable_sync_models import (
    LovableOwnerAlias,
    LovableParityReport,
    LovableSyncState,
    SyncTrigger,
)
from app.legacy_import.models import MatterSourceReference
from app.legacy_import.parity import oracle, verifier
from app.matters.models import Matter
from app.workflow.models import NextAction
from tests import factories
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import AVA, TALLINN, UKU, build_world, ref, source_id

pytestmark = pytest.mark.django_db

TAKEN = dt.datetime(2026, 11, 12, 3, 0, tzinfo=TALLINN)
KNOWN = {"liik": "Kindla kuupäevaga jõustumine", "kuupaev": "2099-07-01", "tapsustus": None}
GENERAL = {"liik": "Üldises korras", "kuupaev": None, "tapsustus": None}
#: Lovable's word for «no one» (a vocabulary value, not a person's name).
NO_OWNER = "Vastutaja puudub"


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


def _set_pair(n: int, source: str, target_pk: Any) -> None:
    state = LovableSyncState.objects.get(matter=_matter(n))
    applied = dict(state.applied)
    applied["owner"] = {**(applied.get("owner") or {}), "source": source, "target": str(target_pk)}
    LovableSyncState.objects.filter(pk=state.pk).update(applied=applied)


# -- INTA-01: an engine-written pairing is never proof --------------------------------------------


def test_m2_a_wrong_owner_the_engine_also_wrote_into_its_baseline_is_a_difference(db, pilot_on):
    """Lovable names Ava; the engine assigned Uku and recorded (Ava → Uku). Ava's own account
    answers to the name, so the oracle expects Ava: the wrong owner is a MISMATCH."""
    world = build_world(1)
    uku = world.people[UKU]
    _set(1, owner=uku)
    _set_pair(1, AVA, uku.pk)
    v = _verdicts(world, _document(world), 1)
    assert v["owner"] == oracle.DIFFERENT


def test_a_name_only_the_engines_pairing_answers_is_explained_never_a_match(db, pilot_on):
    """No alias, no account folds to «A. Näidis»; only the synchronisation's own baseline pairs
    it with Ava. Juristid's owner is Ava: explained (not confirmed), not MATCH."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja="A. Näidis")
    _set_pair(1, "A. Näidis", world.people[AVA].pk)
    v = _verdicts(world, doc, 1)
    assert v["owner"] == oracle.NOT_REPRESENTABLE
    assert v["former_owner"] == oracle.NOT_REPRESENTABLE
    assert oracle.MATCH not in (v["owner"], v["former_owner"])


def test_an_owner_other_than_the_engines_own_pairing_is_still_a_difference(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja="A. Näidis")
    _set_pair(1, "A. Näidis", world.people[AVA].pk)
    _set(1, owner=world.people[UKU])  # neither the pairing's person nor «no one»
    assert _verdicts(world, doc, 1)["former_owner"] == oracle.DIFFERENT


def test_a_lost_name_is_still_a_difference_when_only_the_pairing_answers(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja="A. Näidis")
    _set_pair(1, "A. Näidis", world.people[AVA].pk)
    _set(1, owner=None, former_owner_name="")  # no owner and the name not kept
    assert _verdicts(world, doc, 1)["former_owner"] == oracle.DIFFERENT


def test_a_pinned_alias_confirms_the_name_and_makes_it_a_match(db, pilot_on):
    """What makes such a name verifiable again: a person pins it (ADR 0220 §3) — since r104
    (J-15 D1, owner 30.11.2026) with the independent evidence stated in its note; an alias with
    none stays unverified (`test_parity_decisions_r104.py`)."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja="A. Näidis")
    LovableOwnerAlias.objects.create(
        name="A. Näidis",
        name_key="a. naidis",
        user=world.people[AVA],
        note="Tõend: konto: sisselogimisnimi ava.naidis",
    )
    v = _verdicts(world, doc, 1)
    assert (v["owner"], v["former_owner"]) == (oracle.MATCH, oracle.MATCH)


# -- INTA-02: owners are compared by account ----------------------------------------------------


def test_m3_a_namesake_account_is_never_a_match(db, pilot_on):
    """Counter-case (already so at r99 without a pairing): two accounts answer to the name."""
    world = build_world(1)
    namesake = factories.UserFactory(display_name="Ava  Näidis")  # folds to Ava's name too
    _set(1, owner=namesake)
    # Two active accounts answer to the name: no answer, so the oracle states no owner — and
    # the namesake is never a match.
    assert _verdicts(world, _document(world), 1)["owner"] != oracle.MATCH


def test_an_owner_compared_by_account_not_by_display_name(db, pilot_on):
    """The alias names Ava; a second, active account carries the same display name and owns
    the Teema: the person differs, so it is a difference (r99 read both as «Ava Näidis»). The
    alias states its evidence: since J-15 D1 (owner 30.11.2026) one without it confirms nothing."""
    world = build_world(1)
    LovableOwnerAlias.objects.create(
        name=AVA,
        name_key="ava naidis",
        user=world.people[AVA],
        note="Tõend: konto: sisselogimisnimi ava.naidis",
    )
    namesake = factories.UserFactory(display_name=AVA)
    _set(1, owner=namesake)
    assert _verdicts(world, _document(world), 1)["owner"] == oracle.DIFFERENT


# -- INTA-03: «lõpetatud» is compared ------------------------------------------------------------


def _lopetatud(world: Any) -> dict[str, Any]:
    doc = _document(world)
    _row(doc, 1).update(hetkeseis="lõpetatud", jargmiseks="", tegevuse_tahtaeg=None)
    return doc


def test_m6_a_lopetatud_teema_open_in_juristid_is_a_difference(db, pilot_on):
    world = build_world(1)
    NextAction.objects.filter(matter=_matter(1)).delete()
    v = _verdicts(world, _lopetatud(world), 1)
    assert _matter(1).is_open
    assert v["lifecycle"] == oracle.DIFFERENT
    assert v["stage"] == oracle.NOT_REPRESENTABLE  # Lovable states no stage


@pytest.mark.parametrize("disposition", ["COMPLETED", "MONITORING_STOPPED", ""])
def test_a_lopetatud_teema_closed_for_any_reason_is_a_match(db, pilot_on, disposition):
    """Any closure is it (docs/adr/0213 §10.4 rule 4): the blank reason of a history Teema too."""
    world = build_world(1, closed=(1,))
    _set(1, disposition=disposition, record_mode="ARCHIVE", closed_at=None)
    v = _verdicts(world, _lopetatud(world), 1)
    assert v["lifecycle"] == oracle.MATCH
    assert v["stage"] == oracle.NOT_REPRESENTABLE


def test_the_engine_agrees_that_any_closure_is_lopetatud():
    desired, hold = lovable_sync.desired_lifecycle("lõpetatud", [], matter_id="x")
    assert hold == "" and desired is not None and desired["open"] is False
    assert desired["disposition"] is None  # «any»
    assert (
        oracle.expected(
            {"hetkeseis": "lõpetatud"}, commencements=[], successor_ids=[], today=TAKEN.date()
        )["lifecycle"]
        == oracle.ANY_CLOSURE
    )


# -- INTA-04: a blank OneNote link is compared --------------------------------------------------


def _no_link(n: int) -> None:
    """Juristid's newest Lovable reference carries no link (an imported reference is immutable,
    so the import's row is replaced by one with a blank URL, as the night appends one)."""
    MatterSourceReference.objects.filter(matter=_matter(n), source_system="LOVABLE").delete()


def test_m7_blank_in_lovable_and_none_in_juristid_is_a_match(db, pilot_on):
    world = build_world(1)
    _no_link(1)
    doc = _document(world)
    _row(doc, 1).update(onenote_link="  ")
    assert _verdicts(world, doc, 1)["onenote_link"] == oracle.MATCH


def test_blank_in_lovable_while_juristid_keeps_a_link_is_a_difference(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(onenote_link="")
    assert _verdicts(world, doc, 1)["onenote_link"] == oracle.DIFFERENT


@pytest.mark.parametrize("link", ["http://example.invalid/naidis", "onenote:naidis"])
def test_only_a_non_blank_non_https_link_is_not_representable(db, pilot_on, link):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(onenote_link=link)
    assert _verdicts(world, doc, 1)["onenote_link"] == oracle.NOT_REPRESENTABLE


# -- CODE-04: one unreadable value never ends the comparison ------------------------------------


@pytest.mark.parametrize(
    ("valja", "valja_kuupaev"),
    [("31.2.2026", None), ("31.2.2026.", None), ("", "2026-02-31"), ("2026-02-31", None)],
)
def test_an_impossible_sent_day_is_held_not_an_error(valja, valja_kuupaev):
    said = oracle.sent_statement(valja, valja_kuupaev, today=dt.date(2026, 11, 30))
    assert said == ("HELD", None)


def test_an_impossible_day_in_any_dated_column_reads_as_no_day(db, pilot_on):
    world = build_world(2)
    doc = _document(world)
    _row(doc, 1).update(valja="31.2.2026", arvamuse_tahtaeg="2099-02-31", sisse="2026-13-01")
    report = verifier.verify(verifier.view_from_snapshot(doc, TAKEN), today=world.today)
    assert report.teemad == 2 and report.counts[verifier.UNVERIFIED] == 0
    assert (ref(1), "opinion_outcome") in report.explained
    assert (ref(1), "received") in report.mismatches  # Juristid holds a day Lovable no longer


def test_a_teema_whose_row_cannot_be_read_is_unverified_alone(db, pilot_on, monkeypatch):
    """Whatever breaks on one row is that Teema's UNVERIFIED, and the run still compares the
    rest — never no report at all."""
    world = build_world(3)
    real = oracle.observed

    def broken(matter: Any, **kw: Any) -> Any:
        if matter.reference_number == 2:
            raise ValueError("Näidis: an unreadable value")
        return real(matter, **kw)

    monkeypatch.setattr(oracle, "observed", broken)
    report = verifier.verify(
        verifier.view_from_snapshot(_document(world), TAKEN), today=world.today
    )
    assert report.unverified == [(ref(2), "*")]
    assert report.teemad == 3 and report.counts[verifier.MATCH] > 0
    assert not report.clean


# -- CODE-05: where the contract decides, oracle and engine agree --------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "jõustunud",
        "Jõustunud",
        " JÕUSTUNUD ",
        "rohkem ei tegele",
        "Rohkem ei tegele",
        "rohkem pole tegevusi plaanis",
        "joustunud",
        "lõpetatud",
        "Riigikogus",
    ],
)
def test_a_closing_word_closes_in_the_oracle_exactly_as_the_contract_reads_it(label):
    """docs/adr/0213 §10.4 rules 2–3: «jõustunud» / «rohkem ei tegele» / «rohkem pole tegevusi
    plaanis», case and spacing aside, close with their reason; a spelling the contract does
    not fold («joustunud») is held by the engine and not representable to the oracle."""
    desired, hold = lovable_sync.desired_lifecycle(label, [], matter_id="x")
    want = oracle.expected(
        {"hetkeseis": label}, commencements=[], successor_ids=[], today=TAKEN.date()
    )["lifecycle"]
    if desired is None:
        assert hold and want == oracle.NOT_REPRESENTABLE
    elif desired["disposition"] is None:
        assert want == oracle.ANY_CLOSURE
    else:
        assert want == {
            "open": desired["open"],
            "disposition": desired["disposition"],
            "successor": None,
        }


def test_a_capitalised_finished_stage_states_no_stage_to_the_oracle():
    """The stage moves only on the exact form label; another spelling keeps it (§10.4 rule 3)."""
    want = oracle.expected(
        {"hetkeseis": "Jõustunud"}, commencements=[], successor_ids=[], today=TAKEN.date()
    )
    assert want["stage"] == oracle.NOT_REPRESENTABLE


@pytest.mark.parametrize(
    "valja", ["12.3.2026", "12.3.2026.", "12.03.2026", "2026-03-12", "ei saatnud", "Ei saatnud."]
)
def test_a_sent_day_or_ei_saatnud_reads_alike_in_oracle_and_engine(valja):
    today = dt.date(2026, 11, 30)
    engine, hold = lovable_sync.desired_outcome(
        {"sent": valja, "sent_date": None, "addressee": ""}, today=today
    )
    assert not hold and engine is not None
    assert oracle.sent_statement(valja, None, today=today) == (engine["outcome"], engine["date"])


@pytest.mark.parametrize("valja", ["ei saatnud?", "ei saatnud,"])
def test_punctuation_around_ei_saatnud_is_not_decided_and_never_a_match(valja):
    """The engine strips it; the contract does not say so (`KNOWN_DIVERGENCES`): held.
    J-15 D2 (owner 30.11.2026) decided quotes and a closing «.»/«!» («Ei saatnud!»,
    ««ei saatnud»» — the r101 cases here) as «ei saatnud»; other punctuation stays held."""
    assert oracle.sent_statement(valja, None, today=dt.date(2026, 11, 30)) == ("HELD", None)
    assert "opinion, other punctuation around «ei saatnud»" in oracle.KNOWN_DIVERGENCES


def test_a_repeated_commencement_row_is_one_commencement(db, pilot_on):
    """§10.6: a set by (kind, day, scope note) — the engine writes one; so does the oracle."""
    world = build_world(1)
    doc = _document(world)
    doc["cohort"][source_id(ref(1))]["commencements"] = [
        {**GENERAL, "id": "c1", "position": 0},
        {**GENERAL, "id": "c2", "position": 1},
    ]
    from app.intelligence.models import MatterEffectiveDate

    MatterEffectiveDate.objects.create(matter=_matter(1), kind="GENERAL_ORDER", status="ACTIVE")
    assert _verdicts(world, doc, 1)["commencements"] == oracle.MATCH


def test_a_fixed_day_at_a_label_outside_the_form_is_not_compared(db, pilot_on):
    """A label outside the form and the older labels: not decided, so neither a match nor a
    false difference. (r101 used «ootan jõustumist»; J-15 D3, owner 30.11.2026, made it the same
    stage as «jõustumise ootel» — compared in `test_parity_decisions_r104.py`.)"""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(hetkeseis="ootel kuni sügiseni")
    doc["cohort"][source_id(ref(1))]["commencements"] = [{**KNOWN, "id": "c", "position": 0}]
    assert _verdicts(world, doc, 1)["commencements"] == oracle.NOT_REPRESENTABLE


def test_a_fixed_day_at_a_form_stage_is_still_compared(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    doc["cohort"][source_id(ref(1))]["commencements"] = [{**KNOWN, "id": "c", "position": 0}]
    assert _verdicts(world, doc, 1)["commencements"] == oracle.DIFFERENT  # Juristid has none


def test_vastutaja_puudub_in_the_owner_column_names_no_one(db, pilot_on):
    """r101 left it undecided (former owner NOT_REPRESENTABLE). J-15 D4 (owner 30.11.2026):
    «no one» in either column — the name the old night kept is now a difference until the
    corrected night clears it; the owner stays not representable."""
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(vastutaja=NO_OWNER, uus_vastutaja="")
    _set(1, former_owner_name=NO_OWNER)  # what the engine kept before r104
    v = _verdicts(world, doc, 1)
    assert v["former_owner"] == oracle.DIFFERENT and v["owner"] == oracle.NOT_REPRESENTABLE


def test_vastutaja_puudub_as_the_new_owner_still_expects_no_former_name(db, pilot_on):
    world = build_world(1)
    doc = _document(world)
    _row(doc, 1).update(uus_vastutaja=f"{NO_OWNER}.")
    _set(1, former_owner_name="Ava Näidis")
    assert _verdicts(world, doc, 1)["former_owner"] == oracle.DIFFERENT


# -- INTA-07: identity is checked, not assumed ----------------------------------------------------


def test_a_state_whose_teema_is_another_number_is_not_compared(db, pilot_on):
    """Two states' Teemad swapped: the id still joins row and state, but the numbers disagree."""
    world = build_world(2)
    one, two = (LovableSyncState.objects.get(matter=_matter(n)) for n in (1, 2))
    m1, m2 = one.matter_id, two.matter_id
    # Swap through a temporary third Teema to keep the one-to-one column unique.
    spare = factories.MatterFactory()
    LovableSyncState.objects.filter(pk=one.pk).update(matter_id=spare.pk)
    LovableSyncState.objects.filter(pk=two.pk).update(matter_id=m1)
    LovableSyncState.objects.filter(pk=one.pk).update(matter_id=m2)
    view = verifier.view_from_snapshot(_document(world), TAKEN)
    found = {(c.reference, c.field): c for c in oracle.compare(view, today=world.today)}
    for n in (1, 2):
        compared = found[(ref(n), "*")]
        assert (compared.verdict, compared.lovable) == (oracle.NOT_COMPARED, "identity mismatch")


# -- INTA-05: a stored report goes stale, and the headline names what was not compared ----------


def _clean_snapshot_report() -> LovableParityReport:
    return LovableParityReport.objects.create(
        at=TAKEN,
        mode="full",
        source="snapshot",
        snapshot_taken_at=TAKEN,
        snapshot_sha256="b" * 64,
        run_key="2026-11-12",
        teemad=10,
        eligible=10,
        counts={"MATCH": 80, "EXPLAINED_DIFFERENCE": 50, "MISMATCH": 0, "UNVERIFIED": 0},
        mismatches=[],
        held=[],
        unverified=[],
    )


def test_m13_a_stored_report_is_outdated_when_the_nights_stop(db):
    _clean_snapshot_report()
    later = TAKEN + dt.timedelta(days=30)
    (view,) = lovable_diagnostics.collect(now=later).parity
    assert view.currency == lovable_diagnostics.OUTDATED
    assert view.status == lovable_diagnostics.STALE_CLEAN
    level, _ = lovable_diagnostics.overview_signal(now=later)
    assert level != "ok"


def test_a_stored_report_is_current_within_a_night(db):
    _clean_snapshot_report()
    (view,) = lovable_diagnostics.collect(now=TAKEN + dt.timedelta(hours=20)).parity
    assert view.currency == lovable_diagnostics.CURRENT
    assert view.status == lovable_diagnostics.VERIFIED


def test_the_green_headline_names_the_fields_not_compared(db):
    _clean_snapshot_report()
    (view,) = lovable_diagnostics.collect(now=TAKEN + dt.timedelta(hours=1)).parity
    assert view.status == lovable_diagnostics.VERIFIED
    assert "Kogu register on kooskõlas" not in view.headline
    assert "50 välja 130-st jäi võrdlemata" in view.headline


def test_a_newer_stored_reading_of_a_failed_night_also_outdates_the_report(db):
    from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncMode, SyncRunStatus

    _clean_snapshot_report()
    LovableSyncRun.objects.create(
        run_key="2026-11-13",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        status=SyncRunStatus.FAILED,
        started_at=TAKEN + dt.timedelta(hours=20),
        snapshot_taken_at=TAKEN + dt.timedelta(hours=20),
        mapping_version="x",
    )
    (view,) = lovable_diagnostics.collect(now=TAKEN + dt.timedelta(hours=21)).parity
    assert view.currency == lovable_diagnostics.OUTDATED


# -- INTA-10: the command records the population it compared ----------------------------------


def test_the_command_records_every_compared_teema_as_eligible(db, pilot_on):
    world = build_world(3)
    world.lovable.edit(ref(3), operatiivne_ulatus=False)  # a history-like Teema with a state
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    assert run.status == "SUCCEEDED", run.error
    with pytest.raises(SystemExit):
        call_command("lovable_parity", "--record", stdout=io.StringIO())
    stored = LovableParityReport.objects.get()
    assert stored.teemad == 3 and stored.eligible == 3


# -- fresh mode: the corrections hold, and a source change is still a source change -------------


def _fresh(world: Any) -> verifier.Report:
    moment = world.runs[-1].started_at + dt.timedelta(hours=2)
    return parity_fresh.run_fresh(
        world.lovable, now=lambda: moment, pause=lambda _s: None, record=False
    )


def test_a_fresh_reading_compares_a_lopetatud_teema_and_a_blank_link(world):
    world.lovable.edit(ref(1), hetkeseis="lõpetatud", jargmiseks="", tegevuse_tahtaeg=None)
    world.lovable.edit(ref(2), onenote_link="")
    world.run(trigger=SyncTrigger.SCHEDULED)
    report = _fresh(world)
    # The night holds «lõpetatud» on an open Teema (CLOSURE_REASON_UNKNOWN) and keeps the
    # removed link: both are differences now, never explained.
    assert (ref(1), "lifecycle") in report.mismatches
    assert (ref(2), "onenote_link") in report.mismatches
    assert (ref(1), "lifecycle") not in report.explained
    assert not report.clean


def test_a_source_change_during_fresh_verification_is_a_change_not_a_mismatch(world):
    world.run(trigger=SyncTrigger.SCHEDULED)
    # Lovable finishes the Teema (any reason) and drops its link after the night.
    world.lovable.edit(ref(1), hetkeseis="lõpetatud", jargmiseks="", tegevuse_tahtaeg=None)
    world.lovable.edit(ref(2), onenote_link="")
    report = _fresh(world)
    assert (ref(1), "lifecycle") in report.changed_since_sync
    assert (ref(2), "onenote_link") in report.changed_since_sync
    assert report.mismatches == []
    assert report.source_changes.get("changed") == [ref(1), ref(2)]

"""What the newest reviewed snapshot leaves on a Teema, and what its page says.

Four source facts have to survive the trip from a spreadsheet cell to a page a
lawyer reads: the two feedback counts, `VÄLJA`, `KELLELE` and `HETKESEIS`. Two
mistakes are asserted directly, because both were made once already somewhere
in this codebase:

* a blank is not a zero, and
* "the cell holds something" is not "the cell holds a date".

Every title, name, institution and sentence below is invented. No Koda row
appears in a fixture (master specification 5.3, 23.5).
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.legacy_import.current_state import CurrentRegisterState, RegisterCurrency
from app.legacy_import.final_cutover import (
    apply_cutover_plan,
    build_cutover_plan,
    rebuild_current_state,
)
from app.legacy_import.register_semantics import AddresseeCardinality, OpinionSentState
from app.matters.enums import RecordMode
from app.matters.matter_create_services import create_imported_matter
from app.matters.models import Matter
from app.submissions.models import Submission
from app.workflow.enums import ActionKind, DateSemantics
from app.workflow.models import StageVocabulary
from app.workflow.services import set_next_action
from tests.synthetic_cutover import approve_snapshot
from tests.synthetic_portfolio import (
    CURRENT_YEAR,
    MINISTRY_NAME,
    add_source_reference,
    build_people,
    build_register,
    snapshot_for,
)

pytestmark = pytest.mark.django_db

SNAPSHOT = snapshot_for("refresh-28-08")
OLDER_SNAPSHOT = snapshot_for("refresh-21-08")

#: An invented instruction, the way the register writes one.
WAIT_AND_REVIEW = "ootan valitsusele saatmist, vaata üle 15.09"

LIVE_STATUS = "kooskõlastusringil"

#: The reviewed label one stage further on, so a fixture can move a HETKESEIS
#: without inventing vocabulary.
GOVERNMENT_STATUS = "valitsuses"

#: The page's label for the register's own feedback observation, in full. The
#: engagement composer carries a placeholder that begins with the same two
#: words, so a shorter needle would match a page that rendered no counts.
FEEDBACK_LABEL = "Liikmete tagasiside · registri vaatlus"


@pytest.fixture
def world(monkeypatch):
    """A minimal maintained register: people, a ministry, and one snapshot."""
    approve_snapshot(monkeypatch, sha256=SNAPSHOT)
    people = build_people()
    register = build_register(people)
    register.snapshot = SNAPSHOT
    return register


def add_matter(
    register,
    *,
    title: str,
    reference: int,
    year: int = CURRENT_YEAR,
    snapshot: str = SNAPSHOT,
    record_mode: str = RecordMode.FULL,
    **cells,
) -> Matter:
    """One imported Matter with one register row behind it."""
    matter = create_imported_matter(
        title=title,
        reference_year=year,
        reference_number=reference,
        record_mode=record_mode,
    )
    add_source_reference(
        register,
        matter,
        year=year,
        snapshot=snapshot,
        status_cell=cells.pop("status_cell", LIVE_STATUS),
        **cells,
    )
    return matter


def restate(register, matter: Matter, *, year: int = CURRENT_YEAR, **cells):
    """What a newer workbook does to a Matter that already has a row.

    It adds one, and it does not remove the old one. Source references are
    immutable evidence — ``CurrentRegisterState`` even PROTECTs them, so an
    attempt to delete one raises — and the reconciliation resolves a Matter to
    the *last* row the snapshot names it on. Modelling a refresh as a deletion
    would test a shape the architecture forbids.
    """
    return add_source_reference(
        register,
        matter,
        year=year,
        snapshot=SNAPSHOT,
        status_cell=cells.pop("status_cell", LIVE_STATUS),
        **cells,
    )


def state_for(matter: Matter) -> CurrentRegisterState:
    return CurrentRegisterState.objects.get(matter=matter)


def refresh() -> None:
    """Reconcile the portfolio with the reviewed snapshot, as the cutover did."""
    apply_cutover_plan(build_cutover_plan(snapshot_sha256=SNAPSHOT))


# ---------------------------------------------------------------------------
# The two feedback counts
# ---------------------------------------------------------------------------


def test_a_blank_feedback_cell_is_not_a_zero(world):
    """The distinction the whole feature turns on.

    A blank means nobody wrote the number down. A written zero means somebody
    measured and the answer was none. Stored as one value, no later run could
    ever tell them apart again — and the page would report 124 measurements as
    gaps, or 19 gaps as measured zeros.
    """
    measured = add_matter(
        world,
        title="Sünteetiline pakendieelnõu",
        reference=1,
        feedback_requested_cell="220",
        feedback_responded_cell="0",
    )
    unrecorded = add_matter(world, title="Sünteetiline energiaeelnõu", reference=2)

    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    assert state_for(measured).member_feedback_requested == 220
    assert state_for(measured).member_feedback_responded == 0
    assert state_for(unrecorded).member_feedback_requested is None
    assert state_for(unrecorded).member_feedback_responded is None


@pytest.mark.parametrize("year", [2025, 2026])
def test_both_maintained_sheets_keep_the_blank_zero_distinction(world, year):
    """The columns exist on both maintained sheets and mean the same thing."""
    measured = add_matter(
        world,
        title=f"Sünteetiline {year} eelnõu, mõõdetud",
        reference=10 + year,
        year=year,
        feedback_responded_cell="0",
    )
    blank = add_matter(
        world, title=f"Sünteetiline {year} eelnõu, kirjeta", reference=20 + year, year=year
    )

    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    assert state_for(measured).member_feedback_responded == 0
    assert state_for(blank).member_feedback_responded is None


def test_rebuilding_preserves_the_exact_counts(world):
    """Derived, so it must survive being thrown away and rebuilt."""
    matter = add_matter(
        world,
        title="Sünteetiline jäätmeeelnõu",
        reference=3,
        feedback_requested_cell="273",
        feedback_responded_cell="5",
    )

    for _ in range(2):
        rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    assert state_for(matter).member_feedback_requested == 273
    assert state_for(matter).member_feedback_responded == 5


def test_a_newer_snapshot_moves_the_counts_and_can_empty_them(world, monkeypatch):
    """A refresh is a refresh: the newer workbook replaces the interpretation.

    Including downward, and including to nothing. If a later snapshot no longer
    records the number, the derived row must say *not recorded* rather than keep
    a figure the current source does not contain.
    """
    matter = add_matter(
        world, title="Sünteetiline kliimaeelnõu", reference=4, feedback_requested_cell="100"
    )
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))
    assert state_for(matter).member_feedback_requested == 100

    restate(world, matter, feedback_requested_cell="0")
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))
    assert state_for(matter).member_feedback_requested == 0

    restate(world, matter)
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))
    assert state_for(matter).member_feedback_requested is None


def test_nothing_divides_one_count_by_the_other(world):
    """No response rate exists on the model.

    The register's own contract says the columns are not subsets of one
    another, and the real data holds rows where more members answered than were
    asked directly. A rate computed from them would be wrong and would look
    authoritative.
    """
    matter = add_matter(
        world,
        title="Sünteetiline D",
        reference=8,
        feedback_requested_cell="4",
        feedback_responded_cell="9",
    )
    refresh()

    assert state_for(matter).member_feedback_requested == 4
    assert state_for(matter).member_feedback_responded == 9
    assert not hasattr(CurrentRegisterState, "member_feedback_rate")


# ---------------------------------------------------------------------------
# VÄLJA
# ---------------------------------------------------------------------------


def test_ei_saatnud_is_not_rendered_as_a_sent_date(world):
    """A recorded decision, not an unreadable date and not an unfinished draft.

    ``opinion_sent_recorded`` is true — something *is* written — and that is
    what the drafting queryset asks. What the page needs is the third answer:
    the register says Koda did not send one.
    """
    matter = add_matter(
        world, title="Sünteetiline varjendieelnõu", reference=9, opinion_sent_cell="ei saatnud"
    )
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    state = state_for(matter)
    assert state.opinion_sent_state == OpinionSentState.NOT_SENT
    assert state.opinion_not_sent is True
    assert state.opinion_sent_date is None
    assert state.opinion_sent_recorded is True


@pytest.mark.parametrize(
    ("cell", "expected", "recorded"),
    [
        ("10.03.2026", OpinionSentState.DATE, True),
        ("ei saatnud", OpinionSentState.NOT_SENT, True),
        ("saadetud koos teisega", OpinionSentState.RECORDED_OTHER, True),
        ("", OpinionSentState.BLANK, False),
    ],
)
def test_valja_is_read_as_four_answers(world, cell, expected, recorded):
    matter = add_matter(
        world, title=f"Sünteetiline eelnõu {expected}", reference=100, opinion_sent_cell=cell
    )
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    state = state_for(matter)
    assert state.opinion_sent_state == expected
    assert state.opinion_sent_recorded is recorded


def test_a_valja_date_never_creates_a_submission(world):
    """DATA-001, restated where somebody would be tempted to break it.

    A sent opinion's canonical record needs immutable final evidence. A
    spreadsheet cell is not evidence, and a Submission created from one would be
    indistinguishable afterwards from a real one.
    """
    add_matter(
        world, title="Sünteetiline maksueelnõu", reference=11, opinion_sent_cell="10.03.2026"
    )
    before = Submission.objects.count()

    refresh()

    assert Submission.objects.count() == before


# ---------------------------------------------------------------------------
# KELLELE
# ---------------------------------------------------------------------------


def test_a_multi_addressee_cell_is_not_reduced_to_the_first_organisation(world):
    """Three ministries stay three, and the canonical field is left alone.

    Taking the first would record — with no trace of the choice — that Koda
    wrote to one body when it wrote to three.
    """
    matter = add_matter(
        world,
        title="Sünteetiline riigikaitse-eelnõu",
        reference=12,
        addressee_cell=f"{MINISTRY_NAME}, Näidisamet, Näidiskomisjon",
    )
    before = matter.addressee_organisation_id

    refresh()

    state = state_for(matter)
    assert state.addressee_cardinality == AddresseeCardinality.MULTIPLE
    assert state.addressees == (MINISTRY_NAME, "Näidisamet", "Näidiskomisjon")
    matter.refresh_from_db()
    assert matter.addressee_organisation_id == before


def test_a_ministry_name_containing_ja_is_one_organisation(world):
    """The trap the separator set exists to avoid.

    Estonian ministries are called *X- ja Y-ministeerium*. Splitting on ``ja``
    reads almost every single addressee in the real register as a pair and
    invents an organisation for each one.
    """
    matter = add_matter(
        world,
        title="Sünteetiline majanduseelnõu",
        reference=13,
        addressee_cell="Majandus- ja Näidisministeerium",
    )
    rebuild_current_state(build_cutover_plan(snapshot_sha256=SNAPSHOT))

    state = state_for(matter)
    assert state.addressee_cardinality == AddresseeCardinality.SINGLE
    assert state.addressees == ("Majandus- ja Näidisministeerium",)


def test_a_single_resolvable_addressee_does_update_the_canonical_field(world):
    """The other side of the rule, so it is visibly not a blanket refusal."""
    matter = add_matter(
        world, title="Sünteetiline energiaeelnõu II", reference=14, addressee_cell=MINISTRY_NAME
    )
    assert matter.addressee_organisation_id is None

    refresh()

    matter.refresh_from_db()
    assert matter.addressee_organisation is not None
    assert matter.addressee_organisation.name == MINISTRY_NAME


def test_an_unreadable_organisation_cannot_erase_a_known_one(world):
    """*Do not touch* and *set to nothing* are different instructions.

    A field the source cannot settle is absent from the refresh rather than
    present as ``None``, so a cell nobody can resolve leaves what somebody
    entered exactly where it was.
    """
    matter = add_matter(
        world, title="Sünteetiline tolliseadus", reference=15, addressee_cell=MINISTRY_NAME
    )
    refresh()
    matter.refresh_from_db()
    known = matter.addressee_organisation_id
    assert known is not None

    restate(
        world,
        matter,
        addressee_cell="Tundmatu asutus, mida keegi ei tunne",
    )
    refresh()

    matter.refresh_from_db()
    assert matter.addressee_organisation_id == known


def test_an_unresolvable_owner_cannot_erase_a_known_one(world):
    """The same rule for VASTUTAJA."""
    people = world.people
    matter = add_matter(
        world, title="Sünteetiline tööseadus", reference=16, owner_cell=people.sandra.display_name
    )
    refresh()
    matter.refresh_from_db()
    assert matter.owner_id == people.sandra.pk

    restate(world, matter, owner_cell="Näidis")
    refresh()

    matter.refresh_from_db()
    assert matter.owner_id == people.sandra.pk


def test_a_multi_person_owner_cell_names_nobody(world):
    """One person is never chosen out of a cell naming two.

    Assigning the file to whichever name came first would attribute somebody's
    work to a colleague, which is the failure the resolver refuses outright.
    """
    people = world.people
    matter = add_matter(
        world,
        title="Sünteetiline kaubandusseadus",
        reference=17,
        owner_cell=f"{people.sandra.display_name}, {people.martin.display_name}",
    )
    refresh()

    matter.refresh_from_db()
    assert matter.owner is None


# ---------------------------------------------------------------------------
# HETKESEIS
# ---------------------------------------------------------------------------


def stage_named(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


def matter_in_stage(
    register,
    *,
    title: str,
    reference: int,
    stage: StageVocabulary,
    status_cell: str = LIVE_STATUS,
    **cells,
) -> Matter:
    """One current Matter already sitting in a stage, with its register row.

    ``add_matter`` cannot express this: its keyword arguments are workbook
    cells, and the stage a Matter *holds* is canonical data rather than
    something a fixture writes into a spreadsheet.
    """
    matter = create_imported_matter(
        title=title,
        reference_year=CURRENT_YEAR,
        reference_number=reference,
        record_mode=RecordMode.FULL,
        stage=stage,
    )
    add_source_reference(
        register,
        matter,
        year=CURRENT_YEAR,
        snapshot=SNAPSHOT,
        status_cell=status_cell,
        **cells,
    )
    return matter


def refreshed_stage_moves() -> dict:
    """What the apply actually wrote to ``stage``, read back from the audit."""
    moves = {}
    for event in ChangeEvent.objects.filter(
        event_type=ChangeEventType.MATTER_SOURCE_FIELDS_REFRESHED
    ):
        move = event.payload.get("fields", {}).get("stage")
        if move is not None:
            moves[event.matter_id] = (move["from"], move["to"])
    return moves


def test_only_a_hetkeseis_that_moved_is_written(world):
    """Asserted against the audit trail, and then again over a second run.

    Three rows: one whose ``HETKESEIS`` says where the Matter already is, one
    whose ``HETKESEIS`` has moved, and one the vocabulary cannot read — which
    leaves the field alone rather than moving it to nowhere.
    """
    consultation = stage_named("consultation")
    government = stage_named("government")
    settled = matter_in_stage(
        world,
        title="Sünteetiline korrakaitseseadus",
        reference=34,
        stage=consultation,
        status_cell=LIVE_STATUS,
    )
    moving = matter_in_stage(
        world,
        title="Sünteetiline maapõueseadus",
        reference=35,
        stage=consultation,
        status_cell=GOVERNMENT_STATUS,
    )
    unreadable = matter_in_stage(
        world,
        title="Sünteetiline planeerimisseadus",
        reference=33,
        stage=consultation,
        status_cell="miski, mida sõnastik ei tunne",
    )

    refresh()

    assert refreshed_stage_moves() == {moving.pk: (str(consultation.pk), str(government.pk))}
    for matter, stage in (
        (settled, consultation),
        (moving, government),
        (unreadable, consultation),
    ):
        matter.refresh_from_db()
        assert matter.stage_id == stage.pk

    events = ChangeEvent.objects.count()
    refresh()
    assert ChangeEvent.objects.count() == events


# ---------------------------------------------------------------------------
# The Matter page
# ---------------------------------------------------------------------------


def signed_in_page(client, user, matter) -> str:
    from django.urls import reverse

    client.force_login(user)
    return client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()


def test_the_page_shows_both_counts_and_says_which_is_which(world, client):
    """The line the product owner asked for, in the register's own terms.

    Labelled as the register's observation rather than as live analytics: a
    campaign's recipient count is a different population and belongs on the
    campaign row.
    """
    matter = add_matter(
        world,
        title="Sünteetiline kaasamise eelnõu",
        reference=40,
        feedback_requested_cell="273",
        feedback_responded_cell="5",
    )
    refresh()

    body = signed_in_page(client, world.people.sandra, matter)

    # The full label, not just its first two words: the engagement composer's
    # own placeholder text reads "Näiteks: Liikmete tagasiside küsimine", and a
    # looser assertion would pass on a page that renders nothing at all.
    assert FEEDBACK_LABEL in body
    assert "otse küsitud 273" in body
    assert "vastas 5" in body


def test_a_measured_zero_reads_as_zero_and_a_blank_reads_as_teadmata(world, client):
    """The rendering failure a template filter would have produced silently.

    ``{{ value|default:"—" }}`` renders a measured zero as a missing one,
    because ``0`` is falsy. That is the whole reason the two values are decided
    in Python before the template sees them.
    """
    measured = add_matter(
        world,
        title="Sünteetiline nullvastuse eelnõu",
        reference=41,
        feedback_requested_cell="220",
        feedback_responded_cell="0",
    )
    partial = add_matter(
        world,
        title="Sünteetiline poolik eelnõu",
        reference=42,
        feedback_requested_cell="336",
    )
    refresh()

    body = signed_in_page(client, world.people.sandra, measured)
    assert "otse küsitud 220" in body
    assert "vastas 0" in body
    assert "teadmata" not in body

    body = signed_in_page(client, world.people.sandra, partial)
    assert "otse küsitud 336" in body
    assert "vastas teadmata" in body


def test_a_matter_with_no_counts_shows_no_feedback_line(world, client):
    """Absence is not a zero either, and it is not a row saying so."""
    matter = add_matter(world, title="Sünteetiline vaikne eelnõu", reference=43)
    refresh()

    body = signed_in_page(client, world.people.sandra, matter)
    assert FEEDBACK_LABEL not in body


def test_the_page_says_ei_saatnud_in_words(world, client):
    matter = add_matter(
        world,
        title="Sünteetiline saatmata eelnõu",
        reference=44,
        opinion_sent_cell="ei saatnud",
    )
    refresh()

    body = signed_in_page(client, world.people.sandra, matter)
    assert "ei saatnud" in body


def test_the_page_lists_every_addressee_the_register_named(world, client):
    matter = add_matter(
        world,
        title="Sünteetiline mitme adressaadiga eelnõu",
        reference=45,
        addressee_cell=f"{MINISTRY_NAME}, Näidisamet",
    )
    refresh()

    body = signed_in_page(client, world.people.sandra, matter)
    assert "Adressaadid registris" in body
    assert MINISTRY_NAME in body
    assert "Näidisamet" in body


def test_a_continuation_reference_can_be_followed(world, client):
    """Followable when this database holds the Matter, plain text when not.

    No canonical relationship is created either way; the reference is read at
    render time from the derived state, exactly as the register wrote it.
    """
    successor = add_matter(world, title="Sünteetiline järgnev eelnõu", reference=46)
    predecessor = add_matter(
        world,
        title="Sünteetiline eelnev eelnõu",
        reference=47,
        next_action_cell=f"Jätkub teema {successor.display_reference} all.",
    )
    refresh()

    body = signed_in_page(client, world.people.sandra, predecessor)
    assert "Registri järgi jätkub" in body
    assert str(successor.pk) in body


def test_the_structured_action_reaches_the_page(world, client):
    """An action read out of the register shows the sentence it was read from."""
    matter = add_matter(
        world,
        title="Sünteetiline järgmiseks eelnõu",
        reference=48,
        next_action_cell=WAIT_AND_REVIEW,
    )
    refresh()
    set_next_action(
        matter=matter,
        text=WAIT_AND_REVIEW,
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=dt.date(2026, 9, 15),
        source_text=WAIT_AND_REVIEW,
        provenance={"source": "CURRENT_REGISTER"},
    )

    body = signed_in_page(client, world.people.sandra, matter)
    assert WAIT_AND_REVIEW in body


# ---------------------------------------------------------------------------
# One table, one snapshot
# ---------------------------------------------------------------------------


def test_a_rebuild_leaves_no_row_from_an_older_workbook_behind(world):
    """A Matter whose derived row came from the workbook before this one."""
    add_matter(world, title="Sünteetiline alles eelnõu", reference=60)
    older = add_matter(world, title="Sünteetiline vanema rea eelnõu", reference=61)
    CurrentRegisterState.objects.create(
        matter=older,
        source_reference=older.source_references.first(),
        source_snapshot_sha256=OLDER_SNAPSHOT,
        source_sheet="2026",
        source_row_number=999,
        currency=RegisterCurrency.CURRENT,
        observed_at=timezone.now(),
    )

    refresh()

    digests = CurrentRegisterState.objects.values_list("source_snapshot_sha256", flat=True)
    assert set(digests) == {SNAPSHOT}

"""Matter lifecycle service functions, and the queries behind the surfaces.

Also the N+1 guard: Minu töö and Teemad must not issue a query per row, because
the register is meant to stay usable at years of scale.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters import selectors
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import change_stage, close_matter, reopen_matter
from app.matters.deletion import plan_matter_deletion
from app.matters.matter_create_services import create_matter
from app.matters.matter_edit_services import (
    change_track,
    set_matter_dates,
    set_organisations,
    set_position,
)
from app.matters.models import Matter
from app.matters.response_deadlines import change_response_deadline
from app.workflow.enums import Track
from app.workflow.services import set_next_action
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db


def _days(offset: int):
    return timezone.localdate() + timedelta(days=offset)


# -- creation ---------------------------------------------------------------


def test_only_a_title_is_required(specialist):
    matter = create_matter(title="Pakendiseaduse muutmise eelnõu", actor=specialist)
    assert matter.display_reference
    assert matter.owner is None
    assert matter.stage is None
    assert matter.is_open is True


def test_creation_assigns_a_human_reference(specialist):
    first = create_matter(title="Esimene", actor=specialist)
    second = create_matter(title="Teine", actor=specialist)
    year = timezone.localdate().year
    assert first.reference_year == year
    assert second.reference_number == first.reference_number + 1


def test_creation_is_audited(specialist):
    matter = create_matter(title="Uus", actor=specialist)
    assert ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_CREATED
    ).exists()


def test_an_empty_title_is_refused(specialist):
    with refused("Teema vajab pealkirja."):
        create_matter(title="   ", actor=specialist)


# -- ownership and stage ----------------------------------------------------


def test_assigning_an_owner_is_recorded(normal_matter, specialist, other_specialist):
    assign_matter(matter=normal_matter, owner=other_specialist, actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.owner == other_specialist

    event = ChangeEvent.objects.filter(event_type=ChangeEventType.MATTER_ASSIGNED).latest(
        "created_at"
    )
    assert event.payload["to_name"] == other_specialist.display_name


def test_assigning_the_same_owner_writes_nothing(normal_matter, specialist):
    before = ChangeEvent.objects.count()
    assign_matter(matter=normal_matter, owner=normal_matter.owner, actor=specialist)
    assert ChangeEvent.objects.count() == before


def test_changing_stage_is_recorded_with_both_labels(normal_matter, specialist, stage):
    change_stage(matter=normal_matter, stage=stage, actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.stage == stage

    event = ChangeEvent.objects.get(event_type=ChangeEventType.MATTER_STAGE_CHANGED)
    assert event.payload["to_label"] == stage.label_et


def test_changing_track_is_validated(normal_matter, specialist):
    change_track(matter=normal_matter, track=Track.DOMESTIC, actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.track == Track.DOMESTIC

    with refused("Tundmatu menetlusliik 'NONSENSE'."):
        change_track(matter=normal_matter, track="NONSENSE", actor=specialist)


# -- institutions -----------------------------------------------------------


def test_source_and_addressee_are_independent(normal_matter, specialist):
    """KELLELT and KELLELE are different facts and are never unified."""
    sender = factories.OrganisationFactory(name="Kliimaministeerium")
    recipient = factories.OrganisationFactory(name="Rahandusministeerium")

    set_organisations(matter=normal_matter, source_organisations=[sender], actor=specialist)
    set_organisations(matter=normal_matter, addressee_organisation=recipient, actor=specialist)
    normal_matter.refresh_from_db()

    assert list(normal_matter.source_organisations.all()) == [sender]
    assert normal_matter.addressee_organisation == recipient


def test_setting_one_institution_leaves_the_other_alone(normal_matter, specialist):
    sender = factories.OrganisationFactory()
    recipient = factories.OrganisationFactory()
    set_organisations(
        matter=normal_matter,
        source_organisations=[sender],
        addressee_organisation=recipient,
        actor=specialist,
    )

    set_organisations(matter=normal_matter, source_organisations=[], actor=specialist)
    normal_matter.refresh_from_db()
    assert not normal_matter.source_organisations.exists()
    assert normal_matter.addressee_organisation == recipient


# -- dates and position -----------------------------------------------------


def test_dates_are_recorded_and_clearable(normal_matter, specialist):
    set_matter_dates(matter=normal_matter, received_date=_days(-5), actor=specialist)
    change_response_deadline(matter=normal_matter, deadline=_days(10), actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.received_date == _days(-5)
    assert normal_matter.response_deadline == _days(10)

    change_response_deadline(matter=normal_matter, deadline=None, actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.response_deadline is None
    assert normal_matter.received_date == _days(-5)


def test_position_and_rationale_are_separate(normal_matter, specialist):
    set_position(
        matter=normal_matter,
        position_summary="Koda ei toeta pakendiaktsiisi tõusu.",
        rationale_summary="Liikmete hinnangul kasvab halduskoormus.",
        actor=specialist,
    )
    normal_matter.refresh_from_db()
    assert "pakendiaktsiisi" in normal_matter.position_summary
    assert "halduskoormus" in normal_matter.rationale_summary


# -- closure ----------------------------------------------------------------


def test_closing_requires_a_known_disposition(normal_matter, specialist):
    with refused("Tundmatu lõpetamise põhjus 'MADE_UP'."):
        close_matter(matter=normal_matter, disposition="MADE_UP", actor=specialist)


def test_closing_and_reopening_round_trip(normal_matter, specialist):
    close_matter(matter=normal_matter, disposition="COMPLETED", actor=specialist, reason="Valmis")
    normal_matter.refresh_from_db()
    assert normal_matter.is_open is False
    assert normal_matter.closed_at is not None
    assert normal_matter.closed_by == specialist

    reopen_matter(matter=normal_matter, actor=specialist)
    normal_matter.refresh_from_db()
    assert normal_matter.is_open is True
    assert normal_matter.disposition == ""
    assert normal_matter.closed_at is None

    types = set(
        ChangeEvent.objects.filter(matter=normal_matter).values_list("event_type", flat=True)
    )
    assert {ChangeEventType.MATTER_CLOSED, ChangeEventType.MATTER_REOPENED} <= types


def test_an_ordinary_stage_change_does_not_close_the_matter(normal_matter, specialist):
    """«Jõustumise ootel» is where the process is, not whether Koda is finished.

    «Jõustunud» used to be the example here; since docs/adr/0131 §10 it and
    «Rohkem ei tegele» close the Matter, and every other stage still does not.
    """
    from app.workflow.models import StageVocabulary

    for key in ("awaiting_entry", "parliament", "other"):
        change_stage(
            matter=normal_matter, stage=StageVocabulary.objects.get(key=key), actor=specialist
        )
        normal_matter.refresh_from_db()
        assert normal_matter.is_open is True, key


# -- query cost -------------------------------------------------------------


def test_the_register_does_not_query_per_row(signed_in, specialist):
    """A page of 25 rows must cost a fixed number of queries, not 25 more."""
    for index in range(25):
        matter = factories.MatterFactory(owner=specialist, title=f"Teema {index}")
        set_next_action(
            matter=matter, text=f"Tegevus {index}", actor=specialist, target_date=_days(3)
        )

    url = reverse("matters:matter_list")
    with CaptureQueriesContext(connection) as first:
        signed_in.get(url)

    for index in range(25, 50):
        matter = factories.MatterFactory(owner=specialist, title=f"Teema {index}")
        set_next_action(
            matter=matter, text=f"Tegevus {index}", actor=specialist, target_date=_days(3)
        )

    with CaptureQueriesContext(connection) as second:
        signed_in.get(url)

    # Same page size, twice the data: the query count must not follow the rows.
    assert len(second) == len(first)


def test_my_work_query_count_is_bounded(signed_in, specialist):
    for index in range(20):
        matter = factories.MatterFactory(owner=specialist, title=f"Teema {index}")
        set_next_action(
            matter=matter, text=f"Tegevus {index}", actor=specialist, target_date=_days(2)
        )

    with CaptureQueriesContext(connection) as captured:
        response = signed_in.get(reverse("matters:my_work"))

    assert response.status_code == 200
    # Generous, but far below one-per-row: this catches a regression into N+1,
    # not a precise budget. 40 until «Viimased tegevused» (2026-10-28), which
    # reads each of its sources once, capped (`MINU_ASJAD_BUDGET`). +5 since the
    # person figures count sent opinions from the one reader (docs/adr/0214 §6).
    # +29 for «Selle nädala ülevaade» (r97, docs/adr/0235), −29 again since r100,
    # which restored the page without it (owner's decision of 2026-11-29).
    assert len(captured) < 60


def test_matter_detail_query_count_is_bounded(signed_in, specialist):
    from app.matters.entry_services import add_entry

    matter = factories.MatterFactory(owner=specialist)
    set_next_action(matter=matter, text="Tegevus", actor=specialist, target_date=_days(2))
    for index in range(30):
        add_entry(matter=matter, body=f"<p>Sissekanne {index}</p>", author=specialist)

    with CaptureQueriesContext(connection) as captured:
        response = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))

    assert response.status_code == 200
    # **45, and what the number is made of.**
    #
    # Generous, and deliberately so: like `my_work` above, this catches a
    # regression into N+1 rather than fixing a precise budget. It was 40 until
    # docs/adr/0089 added `Menetluse lingid`, which costs the page exactly one
    # more scoped read whatever the Matter holds — the property is asserted
    # directly, per row count, by `tests/test_procedural_links.py`'s
    # `test_the_rail_card_costs_one_query_however_many_links_there_are`.
    #
    # docs/adr/0091 costs two more, and the measurement is worth recording
    # because two *duplicates* were introduced with them and removed before this
    # number was touched:
    #
    # * the Teema page renders three organisation controls where it rendered one,
    #   and each was reading the catalogue, the usage ranking and the recorded
    #   spellings for itself — four reads apiece. One `read_organisation_choices`
    #   per page now, shared (`app/matters/organisation_fields.py`);
    # * two `Seotud kaasamine` selects were each reading this Matter's
    #   consultations. One `visible_engagements_of` per page now, shared — and the
    #   *queryset* each field validates against is still set per form, so nothing
    #   about the authorization boundary is shared (AUTH-003).
    #
    # What is left is one query per genuinely new thing on the page:
    #
    # * `matters_matterproceduraldevelopment` — the chronology reads the new
    #   canonical record. A record that is rendered must be read.
    # * a second `workflow_stagevocabulary` — `+ Menetluse areng`'s `Hetkeseis`
    #   select offers `active_stages()`, and the header's inline control offers
    #   `stages_including(matter.stage)`. Those are **different sets on purpose**:
    #   the header must keep displaying a retired stage the file already stands
    #   in, and the panel must not offer one for a new choice. Sharing the read
    #   would mean sharing the vocabulary, which would let somebody re-select a
    #   stage the department retired (app/workflow/selectors.py, docs/adr/0032).
    #
    # **52 since docs/adr/0092**, and the seven it added are sources rather than
    # a per-row cost. Four are the substantive history becoming canonical: the
    # sent `Submission`s, their `ADDRESSEE` rows in one prefetch, the open
    # `Järgmiseks` the history is handed so it does not print it a second time,
    # and the final-text link pass that now has something to resolve. Three are
    # `Menetluse kulg`: the stage, track and disposition as they stand — read
    # rather than taken off the instance, because the page's own save path
    # re-renders from a `Matter` fetched before the POST — then the explicit
    # stage history and the reviewed `Õigusakt` keys, the last two only on a
    # file the first does not already place.
    #
    # Still generous and still the same property: this catches a regression into
    # N+1, which is why it is thirty entries and a `<` rather than an exact
    # count. `tests/test_substantive_matter_history.py` measures the
    # projection's own shape directly, at two populations under one budget.
    #
    # **53 since docs/adr/0119**: a file read against no procedure now reads
    # the phases it recorded a step in, so a phase it went through before it
    # lost its pattern stays on the rail. One read, flat in the population.
    #
    # **54 since docs/adr/0133**: `Tööplaan` reads the Matter's plan steps once,
    # and decides which is current from the open action already read. One read,
    # flat in the population and in the plan's length.
    #
    # **56 since the historical-regression round**: the `Arvamuse tähtaeg`
    # history (`MatterResponseDeadline`, read once for the header and the rail)
    # and the plan steps `LISA TEEMALE`'s three forms may name as their work
    # (one read for all three). Each flat in the population.
    #
    # **One fewer since docs/adr/0141**: the fulfillable-steps read went with the
    # visible `Tööplaan`; the plan read stays for `Soovitatud järgmisena`. The
    # ceiling is left where it was.
    #
    # **Plus the deletion plan, measured rather than guessed (docs/adr/0120 §7).**
    # A writer's header asks `plan_matter_deletion` whether `Kustuta` can
    # succeed, and the plan walks the ownership graph — a cost that belongs to
    # the deletion module and is its own to keep. It is measured here on the
    # same Matter and added, so the ceiling on *everything else* stays exactly
    # as tight as it was.
    with CaptureQueriesContext(connection) as plan:
        plan_matter_deletion(matter)
    assert len(captured) < 56 + len(plan)


def test_selectors_reuse_the_prefetched_open_action(specialist):
    matter = factories.MatterFactory(owner=specialist)
    set_next_action(matter=matter, text="Tegevus", actor=specialist, target_date=_days(1))

    rows = list(selectors.matter_list_queryset(specialist))
    with CaptureQueriesContext(connection) as captured:
        for row in rows:
            selectors.current_action_of(row)
    assert len(captured) == 0


def test_matter_str_survives_a_missing_reference():
    archive = factories.ArchiveMatterFactory(title="Ajalooline rida")
    assert "Ajalooline rida" in str(archive)
    assert archive.display_reference == ""


def test_visible_to_is_the_only_supported_read(specialist):
    factories.MatterFactory(owner=specialist)
    assert Matter.objects.visible_to(specialist).count() == 1

"""A Matter may have several senders, and every surface has to mean it.

``KELLELT`` became 0..N in Wave 2. ``KELLELE`` did not: the register's single
counterparty column meant the sender until 2019 and the addressee from 2020, and
the whole import rests on those staying two different facts. So the tests here
come in pairs — one proving the sender side is genuinely plural, one proving the
addressee side did not move with it.

The failure this file exists to catch is the quiet one. A plural control over a
singular store, or a plural store read through ``.first()``, produces a screen
that looks right and a search that silently cannot find half the register.
"""

from __future__ import annotations

import re
import uuid

import pytest
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.matters.matter_create_services import create_matter
from app.matters.matter_edit_services import set_organisations
from app.matters.models import Matter, MatterSourceOrganisation
from app.matters.organisation_fields import organisations_by_usage
from app.matters.register_services import refresh_matter_from_register
from app.matters.service_support import _UNSET
from tests import factories

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")
REGISTER = reverse("matters:matter_list")


def titles_on(response) -> list[str]:
    """The rows the register actually returned.

    Counting a title in the rendered HTML would be a different assertion: the
    register prints a title in both the row and a `title=` attribute, so a
    substring count is two before any join has duplicated anything.
    """
    return [matter.title for matter in response.context["page"].object_list]


def senders_of(matter: Matter) -> set[str]:
    matter.refresh_from_db()
    return {organisation.name for organisation in matter.source_organisations.all()}


def organisation_events(matter: Matter):
    return ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_ORGANISATION_CHANGED
    ).order_by("created_at")


def _metric(viewer, key):
    """One metric over the whole period, for this viewer."""
    import datetime

    from django.utils import timezone

    from app.reporting.context import ReportingContext, parse_period
    from app.reporting.services import compute

    today = datetime.date(2026, 6, 1)
    context = ReportingContext(
        viewer=viewer,
        period=parse_period("koik", today),
        today=today,
        now=timezone.now(),
    )
    return compute(key, context)


# -- creation ---------------------------------------------------------------


def test_a_matter_is_created_with_two_senders(specialist):
    """The service writes the relation after the Matter has a primary key."""
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")

    matter = create_matter(
        title="Kahe saatjaga teema", actor=specialist, source_organisations=[first, second]
    )

    assert senders_of(matter) == {"Aamet", "Bliit"}
    assert MatterSourceOrganisation.objects.filter(matter=matter).count() == 2
    assert (
        ChangeEvent.objects.filter(matter=matter, event_type=ChangeEventType.MATTER_CREATED).count()
        == 1
    )


def test_creation_collapses_a_repeated_sender(specialist):
    organisation = factories.OrganisationFactory()
    matter = create_matter(
        title="Kaks korda sama",
        actor=specialist,
        source_organisations=[organisation, organisation],
    )
    assert MatterSourceOrganisation.objects.filter(matter=matter).count() == 1


def test_creation_without_senders_leaves_the_set_empty(specialist):
    matter = create_matter(title="Saatjata", actor=specialist)
    assert senders_of(matter) == set()


# -- the update service -----------------------------------------------------


def test_setting_a_reordered_equal_set_writes_nothing(normal_matter, specialist):
    """Ordering is not a business fact, so re-submitting the same set is a no-op.

    Pinned because the obvious implementation — clear the relation and re-add —
    would pass every "the senders are right" assertion while touching the rows,
    bumping ``updated_at`` and filing an audit event saying somebody made a
    change they did not make (Agent-E brief 21, 54).
    """
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")
    set_organisations(matter=normal_matter, source_organisations=[first, second], actor=specialist)
    normal_matter.refresh_from_db()

    before_updated = normal_matter.updated_at
    before_events = organisation_events(normal_matter).count()
    before_rows = set(
        MatterSourceOrganisation.objects.filter(matter=normal_matter).values_list("pk", flat=True)
    )

    set_organisations(
        matter=normal_matter, source_organisations=[second, first, first], actor=specialist
    )

    normal_matter.refresh_from_db()
    assert normal_matter.updated_at == before_updated
    assert organisation_events(normal_matter).count() == before_events
    assert (
        set(
            MatterSourceOrganisation.objects.filter(matter=normal_matter).values_list(
                "pk", flat=True
            )
        )
        == before_rows
    )


def test_a_real_sender_change_moves_updated_at(normal_matter, specialist):
    """``.set()`` writes the join table and nothing else (brief 22)."""
    first = factories.OrganisationFactory()
    second = factories.OrganisationFactory()
    set_organisations(matter=normal_matter, source_organisations=[first], actor=specialist)
    normal_matter.refresh_from_db()
    before = normal_matter.updated_at

    set_organisations(matter=normal_matter, source_organisations=[first, second], actor=specialist)

    normal_matter.refresh_from_db()
    assert normal_matter.updated_at > before


def test_clearing_the_senders_is_one_change(normal_matter, specialist):
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")
    set_organisations(matter=normal_matter, source_organisations=[first, second], actor=specialist)
    normal_matter.refresh_from_db()
    before_updated = normal_matter.updated_at
    before_events = organisation_events(normal_matter).count()

    set_organisations(matter=normal_matter, source_organisations=[], actor=specialist)

    normal_matter.refresh_from_db()
    assert senders_of(normal_matter) == set()
    assert organisation_events(normal_matter).count() == before_events + 1
    assert normal_matter.updated_at > before_updated


def test_unset_leaves_the_senders_alone(normal_matter, specialist):
    """``_UNSET`` and ``[]`` are different instructions and must stay different."""
    organisation = factories.OrganisationFactory(name="Aamet")
    set_organisations(matter=normal_matter, source_organisations=[organisation], actor=specialist)

    set_organisations(
        matter=normal_matter,
        addressee_organisation=factories.OrganisationFactory(),
        actor=specialist,
    )

    assert senders_of(normal_matter) == {"Aamet"}


def test_the_audit_event_carries_both_sets_in_full(normal_matter, specialist):
    """Never "from the first sender": the payload has to be the whole set."""
    start = factories.OrganisationFactory(name="Aamet")
    landing_a = factories.OrganisationFactory(name="Bliit")
    landing_b = factories.OrganisationFactory(name="Camet")
    set_organisations(matter=normal_matter, source_organisations=[start], actor=specialist)

    set_organisations(
        matter=normal_matter, source_organisations=[landing_b, landing_a], actor=specialist
    )

    event = organisation_events(normal_matter).last()
    assert event.payload["source_from"]["names"] == ["Aamet"]
    # Sorted by name, so the same set always writes the same payload however the
    # caller happened to order it.
    assert event.payload["source_to"]["names"] == ["Bliit", "Camet"]
    assert event.payload["source_to"]["ids"] == [str(landing_a.pk), str(landing_b.pk)]
    assert "addressee_from" not in event.payload


def test_changing_both_directions_raises_one_event(normal_matter, specialist):
    """One coherent organisation history, not two competing ones (brief 24)."""
    sender = factories.OrganisationFactory(name="Aamet")
    addressee = factories.OrganisationFactory(name="Bliit")

    set_organisations(
        matter=normal_matter,
        source_organisations=[sender],
        addressee_organisation=addressee,
        actor=specialist,
    )

    events = organisation_events(normal_matter)
    assert events.count() == 1
    payload = events.get().payload
    assert payload["source_to"]["names"] == ["Aamet"]
    assert payload["addressee_to"] == "Bliit"
    normal_matter.refresh_from_db()
    assert normal_matter.addressee_organisation == addressee


def test_the_addressee_is_still_one_organisation(normal_matter, specialist):
    """The asymmetry is deliberate and this is where it is pinned."""
    first = factories.OrganisationFactory()
    second = factories.OrganisationFactory()
    set_organisations(matter=normal_matter, addressee_organisation=first, actor=specialist)
    set_organisations(matter=normal_matter, addressee_organisation=second, actor=specialist)

    normal_matter.refresh_from_db()
    assert normal_matter.addressee_organisation == second
    assert not hasattr(Matter, "addressee_organisations")


# -- the register refresh ---------------------------------------------------


def _imported(specialist, **kwargs):
    from app.matters.enums import MatterOrigin, RecordMode

    return factories.MatterFactory(
        owner=specialist,
        origin=MatterOrigin.LEGACY_IMPORT,
        record_mode=RecordMode.FULL,
        **kwargs,
    )


def test_the_register_replaces_the_sender_set_rather_than_adding_to_it(specialist):
    """The authority rule the singular field had, kept (brief 27, 61)."""
    old = factories.OrganisationFactory(name="Aamet")
    fresh = factories.OrganisationFactory(name="Bliit")
    matter = _imported(specialist, source_organisations=[old])

    refresh_matter_from_register(matter=matter, source_organisations=[fresh], actor=specialist)

    assert senders_of(matter) == {"Bliit"}


def test_the_register_refresh_distinguishes_unset_from_empty(specialist):
    organisation = factories.OrganisationFactory(name="Aamet")
    matter = _imported(specialist, source_organisations=[organisation])

    refresh_matter_from_register(
        matter=matter, source_organisations=_UNSET, received_date=None, actor=specialist
    )
    assert senders_of(matter) == {"Aamet"}

    refresh_matter_from_register(matter=matter, source_organisations=[], actor=specialist)
    assert senders_of(matter) == set()


def test_the_register_refresh_files_one_refresh_event(specialist):
    """Not a second organisation-change event beside it (brief 26)."""
    fresh = factories.OrganisationFactory(name="Bliit")
    matter = _imported(specialist)

    _, changed = refresh_matter_from_register(
        matter=matter, source_organisations=[fresh], actor=specialist
    )

    assert changed["source_organisations"] == {"from": [], "to": [str(fresh.pk)]}
    assert organisation_events(matter).count() == 0
    assert (
        ChangeEvent.objects.filter(
            matter=matter, event_type=ChangeEventType.MATTER_SOURCE_FIELDS_REFRESHED
        ).count()
        == 1
    )


def test_an_unchanged_sender_set_makes_the_refresh_a_no_op(specialist):
    organisation = factories.OrganisationFactory()
    matter = _imported(specialist, source_organisations=[organisation])

    _, changed = refresh_matter_from_register(
        matter=matter, source_organisations=[organisation], actor=specialist
    )
    assert changed == {}


# -- the create form and the detail page ------------------------------------


def test_the_create_form_saves_every_ticked_sender(signed_in):
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")

    signed_in.post(
        CREATE,
        {"title": "Kaks saatjat", "source_organisations": [str(first.pk), str(second.pk)]},
    )

    assert senders_of(Matter.objects.get(title="Kaks saatjat")) == {"Aamet", "Bliit"}


def test_the_frequent_and_long_tail_controls_are_unioned(signed_in, specialist):
    """Neither list is privileged; the canonical answer is the union (brief 31)."""
    frequent = factories.OrganisationFactory(name="Aamet")
    for _ in range(3):
        factories.MatterFactory(owner=specialist, source_organisations=[frequent])
    rare = factories.OrganisationFactory(name="Zamet")

    signed_in.post(
        CREATE,
        {
            "title": "Sage ja harv",
            "source_organisations": [str(frequent.pk)],
            "source_organisations_other": [str(rare.pk)],
        },
    )

    assert senders_of(Matter.objects.get(title="Sage ja harv")) == {"Aamet", "Zamet"}


def test_an_organisation_ticked_in_both_controls_appears_once(signed_in):
    organisation = factories.OrganisationFactory()

    signed_in.post(
        CREATE,
        {
            "title": "Kaks korda",
            "source_organisations": [str(organisation.pk)],
            "source_organisations_other": [str(organisation.pk)],
        },
    )

    matter = Matter.objects.get(title="Kaks korda")
    assert MatterSourceOrganisation.objects.filter(matter=matter).count() == 1


def test_the_form_refuses_an_organisation_that_does_not_exist(signed_in):
    """Creating a Matter must not be a way to create institutions (brief 32)."""
    from app.organisations.models import Organisation

    response = signed_in.post(
        CREATE, {"title": "Väljamõeldud", "source_organisations": [str(uuid.uuid4())]}
    )

    assert response.status_code == 400
    assert not Matter.objects.filter(title="Väljamõeldud").exists()
    assert Organisation.objects.count() == 0


def test_the_detail_page_shows_every_sender(signed_in, specialist):
    """The rendered summary, not merely the names appearing somewhere.

    Every organisation's name is on this page anyway — the editor lists the
    whole reference table — so asserting "the name is present" would pass
    against a page that showed only the first sender (Agent-E brief 33).
    """
    first = factories.OrganisationFactory(name="Esimene saatja")
    second = factories.OrganisationFactory(name="Teine saatja")
    factories.OrganisationFactory(name="Kolmas asutus")
    matter = factories.MatterFactory(owner=specialist, source_organisations=[first, second])

    body = signed_in.get(
        reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    ).content.decode()

    assert "Esimene saatja, Teine saatja" in body
    assert "Kolmas asutus," not in body


def test_the_detail_page_survives_a_matter_with_no_sender(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    response = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert response.status_code == 200


# -- inline editing ---------------------------------------------------------


def _update_senders(client, matter: Matter, organisations: list) -> object:
    # The revision a freshly rendered page carries; a save without one is
    # refused as stale (ENG-028).
    from app.matters.matter_edit_services import matter_field_revision

    return client.post(
        reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "source_organisations"}),
        {
            "source_organisations": [str(organisation.pk) for organisation in organisations],
            "revision": matter_field_revision(matter, "source_organisations"),
        },
    )


def test_a_sender_can_be_added_removed_and_replaced(signed_in, specialist):
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")
    third = factories.OrganisationFactory(name="Camet")
    matter = factories.MatterFactory(owner=specialist, source_organisations=[first])

    assert _update_senders(signed_in, matter, [first, second]).status_code == 200
    assert senders_of(matter) == {"Aamet", "Bliit"}

    _update_senders(signed_in, matter, [second])
    assert senders_of(matter) == {"Bliit"}

    _update_senders(signed_in, matter, [third])
    assert senders_of(matter) == {"Camet"}


def test_an_empty_inline_post_clears_every_sender(signed_in, specialist):
    """An HTML form omits unticked boxes, so this is how "none" arrives."""
    organisation = factories.OrganisationFactory()
    matter = factories.MatterFactory(owner=specialist, source_organisations=[organisation])

    assert _update_senders(signed_in, matter, []).status_code == 200
    assert senders_of(matter) == set()


def test_the_inline_editor_offers_checkboxes(signed_in, specialist):
    organisation = factories.OrganisationFactory(name="Aamet")
    matter = factories.MatterFactory(owner=specialist, source_organisations=[organisation])

    body = signed_in.get(
        reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    ).content.decode()

    inputs = re.findall(r"<input[^>]*name=\"source_organisations\"[^>]*>", body)
    assert inputs, "the header offers no sender control at all"
    assert all('type="checkbox"' in tag for tag in inputs)
    # And emphatically not the single-choice control it replaced.
    assert not re.search(r"<select[^>]*name=\"source_organisations\"", body)
    assert sum("checked" in tag for tag in inputs) == 1


# -- search -----------------------------------------------------------------


def test_a_matter_is_found_through_either_sender(signed_in, specialist):
    from app.search.indexing import indexable_matters, refresh_matters
    from app.search.services import search_matters

    alpha = factories.OrganisationFactory(name="Alfaministeerium")
    beta = factories.OrganisationFactory(name="Beetaliit")
    matter = factories.MatterFactory(
        title="Kahe saatjaga otsitav teema",
        owner=specialist,
        source_organisations=[alpha, beta],
    )
    refresh_matters(indexable_matters().filter(pk=matter.pk))

    for term in ("Alfaministeerium", "Beetaliit"):
        hits = [hit.matter.pk for hit in search_matters(query=term, user=specialist)]
        assert hits.count(matter.pk) == 1, term


def test_the_projection_does_not_depend_on_join_order(specialist):
    """Two rebuilds of an unchanged Matter must produce identical text.

    Word order taken from the join table would make every rebuild look like a
    content change and defeat the change detection the index rests on (brief 41).
    """
    from app.search.indexing import indexable_matters, indexed_text_for

    alpha = factories.OrganisationFactory(name="Zetaministeerium")
    beta = factories.OrganisationFactory(name="Alfaliit")
    matter = factories.MatterFactory(owner=specialist, source_organisations=[alpha, beta])

    first = indexed_text_for(indexable_matters().get(pk=matter.pk))
    # Rewriting the relation in the opposite order changes the join table's
    # natural order and must change nothing here.
    matter.source_organisations.clear()
    matter.source_organisations.set([beta, alpha])
    second = indexed_text_for(indexable_matters().get(pk=matter.pk))

    assert first == second
    assert "Alfaliit" in first["alias_text"]
    assert "Zetaministeerium" in first["alias_text"]


# -- filters ----------------------------------------------------------------


def test_filtering_by_any_sender_finds_the_matter_once(signed_in, specialist):
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")
    factories.MatterFactory(
        title="Kahe saatjaga", owner=specialist, source_organisations=[first, second]
    )

    for organisation in (first, second):
        response = signed_in.get(REGISTER, {"saatja": str(organisation.pk), "olek": "koik"})
        assert titles_on(response) == ["Kahe saatjaga"], organisation.name


def test_the_convenience_filter_does_not_duplicate_a_multi_sender_matter(signed_in, specialist):
    """``asutus`` ORs across a many-to-many and a column; the row is still one."""
    organisation = factories.OrganisationFactory()
    other = factories.OrganisationFactory()
    factories.MatterFactory(
        title="Mõlemat pidi",
        owner=specialist,
        source_organisations=[organisation, other],
        addressee_organisation=organisation,
    )

    response = signed_in.get(REGISTER, {"asutus": str(organisation.pk), "olek": "koik"})
    assert titles_on(response) == ["Mõlemat pidi"]


def test_matters_without_any_sender_are_still_findable(signed_in, specialist):
    from app.matters import selectors

    factories.MatterFactory(title="Saatjata teema", owner=specialist)
    factories.MatterFactory(
        title="Saatjaga teema",
        owner=specialist,
        source_organisations=[factories.OrganisationFactory()],
    )

    response = signed_in.get(REGISTER, {"saatja": selectors.MISSING, "olek": "koik"})
    assert titles_on(response) == ["Saatjata teema"]


# -- usage ranking ----------------------------------------------------------


def test_usage_counts_distinct_matters_per_sender(specialist):
    """A Matter with two senders counts once for each (brief 36, 59)."""
    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")

    both = factories.MatterFactory(owner=specialist, source_organisations=[first, second])
    factories.MatterFactory(owner=specialist, source_organisations=[first])
    # Collaborators and policy areas add their own joins. Neither may inflate a
    # sender's count, which is the failure the department head never sees.
    both.collaborators.add(factories.UserFactory(), factories.UserFactory())
    both.policy_areas.add(factories.PolicyAreaFactory(), factories.PolicyAreaFactory())

    ranked = organisations_by_usage(specialist)
    assert ranked[0] == first
    assert second in ranked


def test_a_hidden_matter_does_not_rank_its_sender(specialist, reader, administrator):
    """Ordering derived from records nobody can see would disclose them.

    Since docs/adr/0181 a READER sees the RESTRICTED Matters and ranks as the
    owner does; the viewer they are hidden from is the administrator without a
    grant, for whom they must not move a chip.
    """
    hidden_sender = factories.OrganisationFactory(name="Salajane saatja")
    open_sender = factories.OrganisationFactory(name="Avalik saatja")

    for _ in range(4):
        factories.MatterFactory(
            owner=specialist,
            visibility=Visibility.RESTRICTED,
            source_organisations=[hidden_sender],
        )
    factories.MatterFactory(owner=specialist, source_organisations=[open_sender])

    ranked = organisations_by_usage(reader)
    assert ranked == organisations_by_usage(specialist)
    assert ranked[0] == hidden_sender

    for_outsider = organisations_by_usage(administrator)
    assert for_outsider.index(open_sender) < for_outsider.index(hidden_sender)


# -- reporting --------------------------------------------------------------


def test_the_sender_metric_counts_matters_not_relations(specialist):
    from app.reporting import metric_catalogue as keys

    first = factories.OrganisationFactory(name="Aamet")
    second = factories.OrganisationFactory(name="Bliit")
    factories.MatterFactory(
        owner=specialist, reporting_year=2026, source_organisations=[first, second]
    )
    factories.MatterFactory(owner=specialist, reporting_year=2026, source_organisations=[first])

    result = _metric(specialist, keys.MATTERS_BY_SOURCE_ORGANISATION)

    # Two matters have a sender, and that is the headline — not the three
    # relations behind it.
    assert result.value == 2
    segments = {segment.label: segment.value for segment in result.segments}
    assert segments == {"Aamet": 2, "Bliit": 1}
    assert sum(segments.values()) > result.value
    assert any("mitu saatjat" in note for note in result.notes)


def test_the_csv_export_lists_every_sender(signed_in, specialist):
    first = factories.OrganisationFactory(name="Zetaministeerium")
    second = factories.OrganisationFactory(name="Alfaliit")
    factories.MatterFactory(
        title="Ekspordi teema",
        owner=specialist,
        # The period the export defaults to is the running year (ENG-002).
        reporting_year=timezone.localdate().year,
        source_organisations=[first, second],
    )

    response = signed_in.get(reverse("reporting:export", kwargs={"slug": "teemad"}))
    body = b"".join(response.streaming_content).decode("utf-8-sig")

    assert "Alfaliit; Zetaministeerium" in body


# -- data classification ----------------------------------------------------


def test_sender_cardinality_does_not_affect_the_data_class(specialist):
    """TEST-ness comes from the Matter, never from how many senders it has."""
    from app.matters.enums import MatterDataClass

    matter = create_matter(
        title="Testandmete teema",
        actor=specialist,
        data_class=MatterDataClass.TEST,
        source_organisations=[factories.OrganisationFactory(), factories.OrganisationFactory()],
    )

    assert matter.data_class == MatterDataClass.TEST
    assert matter.source_organisations.count() == 2
    assert matter not in Matter.objects.real_data()


def test_the_purge_planner_owns_the_join_rows_and_not_the_organisations(specialist):
    """The relation is Matter-owned; the reference data is not (brief 69)."""
    from app.matters.enums import MatterDataClass
    from app.matters.purge import build_purge_plan

    organisation = factories.OrganisationFactory()
    create_matter(
        title="Testandmete teema",
        actor=specialist,
        data_class=MatterDataClass.TEST,
        source_organisations=[organisation],
    )

    plan = build_purge_plan([])

    assert plan.count_of(MatterSourceOrganisation._meta.label) == 1
    labels = {group.label for group in plan.owned}
    assert "organisations.Organisation" not in labels
    assert not any(blocker.label == "organisations.Organisation" for blocker in plan.blockers)


# -- query cost -------------------------------------------------------------


def test_rendering_many_senders_costs_no_query_per_row(
    signed_in, specialist, django_assert_max_num_queries
):
    """Plural rendering must be one prefetch, not one query per Matter.

    The failure mode is invisible on a fixture with three rows and ruinous on a
    register with years in it, which is why the assertion is a budget rather
    than a count (Agent-E brief 38, 80).
    """

    def add(count: int) -> None:
        for index in range(count):
            factories.MatterFactory(
                title=f"Teema {index}",
                owner=specialist,
                source_organisations=[
                    factories.OrganisationFactory(),
                    factories.OrganisationFactory(),
                ],
            )

    # 31 rather than 25 since the saved-view chip strip: four counts sharing one
    # break-glass lookup, and one read of who a row may be handed to. None of
    # them scales with rows, which is what this test is about — so it is
    # measured at two sizes rather than one (docs/adr/0042).
    # 36 rather than 31 since the Arvamused section moved onto this page. Five
    # queries, and all five are constant: the bounded opinion rows with their
    # recipient prefetch (three), the real total beside them (one), and the
    # Saadetud tab's figure (one). None of them touches a Matter, so none scales
    # with the register — which is what this test is about, and why it is still
    # measured at two sizes (docs/adr/0047).
    # 37 rather than 36 since ADR 0056: a specialist may now read the archive,
    # so the section pays the sixth query ADR 0047 already wrote down for a
    # reader who may — `visible_archive(viewer).count()`, the Arhiivikirjad tab's
    # figure. Constant like the other five, and it is the whole difference.
    # 32 rather than 37 since PERF-01 stopped asking who the reader is once per
    # `visible_to`. Measured at 26 at both sizes below — the constancy is the
    # claim, and it survived: twenty more Matters with two senders each moved
    # the count by nothing at all.
    add(20)
    with django_assert_max_num_queries(32):
        signed_in.get(REGISTER, {"olek": "koik"}).content.decode()

    add(20)
    with django_assert_max_num_queries(32):
        signed_in.get(REGISTER, {"olek": "koik"}).content.decode()


def test_the_department_overview_prefetches_its_senders(
    signed_in, specialist, django_assert_max_num_queries
):
    """A ceiling, and what it is a ceiling on.

    The property is that the cost does not scale with rows: fifteen Matters with
    two senders each would add at least fifteen queries the moment the prefetch
    is lost, which is an order of magnitude past any headroom here.

    The number moved from 40 when the QA round gave the page two more figures —
    *Arvamusi koostamisel*, and the honest Matter total behind *Vajab
    sekkumist*, which is a union of four populations and cannot be read off the
    capped row list. Every population the page had already resolved is reused
    rather than re-scoped (ADR 0033, `overview.Populations`).

    It moved again to 46 when Aruandlus took over Minu tiim's three period
    counts (docs/adr/0039). Two of the three cost nothing — the month's opinions
    are the Seis strip's own number, resolved once and handed to both, and the
    week's deadlines are counted in Python off the work items the page already
    read. *Sissekandeid sel nädalal* costs two: the aggregate itself, and the
    break-glass lookup behind the `Entry` population, which nothing else on the
    page resolves.

    And to 65 across two changes that landed together. The two department pages
    merged (docs/adr/0049): this reader is a specialist, so no team table and no
    digest were built, but the page now carries Osakonna töö's six-figure Seis
    strip and its two rails alongside Ülevaade's intervention list and area rail.
    And `Arvamuse tähtaeg` became a work source, taking the shared read model
    from two bounded queries to three (ADR 0031 §5).

    It measured 61 then, and the docstring above noted that about half of that
    was `visible_to` resolving the reader's scope. PERF-01 removed almost all of
    that half: `sees_all_restricted` short-circuits on a specialist's role, and
    what a READER still pays is asked once per request rather than once per
    read. Re-measured at **24**, so the ceiling comes down from 65 to 30.

    What this test guards is untouched by any of it: the cost is flat in the
    number of rows, and fifteen Matters with two senders each would add fifteen
    queries the moment the prefetch is lost — which 30 no longer has room for
    and 65 comfortably did.
    """
    for index in range(15):
        factories.MatterFactory(
            title=f"Ulevaate teema {index}",
            owner=specialist,
            source_organisations=[
                factories.OrganisationFactory(),
                factories.OrganisationFactory(),
            ],
        )

    # +3 since the page counts sent opinions from one read of the one reader
    # (docs/adr/0214 §6), whatever the senders.
    # +1 since «Uued eelnõud» (docs/adr/0218 §6): for anyone but the head, whether
    # the head opened that page to everyone is read once, for its link.
    # +1 (QA-04, R14-01): the calendar's roadmap `Jõustumine` estimates, one read
    # with the viewer's visible records as its subquery, whatever the senders.
    # +1 since L-158 (live user test 10.12): the shared work model reads withdrawn-answer reviews.
    with django_assert_max_num_queries(36):
        response = signed_in.get(reverse("matters:department"))
        response.content.decode()


# -- integrity --------------------------------------------------------------


def test_an_organisation_is_protected_while_it_is_a_sender(specialist):
    """The invariant the removed PROTECT foreign key gave (brief 73, 76)."""
    organisation = factories.OrganisationFactory()
    matter = factories.MatterFactory(owner=specialist, source_organisations=[organisation])

    with pytest.raises(ProtectedError):
        organisation.delete()

    set_organisations(matter=matter, source_organisations=[], actor=specialist)
    organisation.delete()

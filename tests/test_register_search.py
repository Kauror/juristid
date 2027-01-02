"""Teemad: the live search box and the Täpsem otsing panel.

Two rules are worth stating up front, because nearly every test below is a
consequence of one of them.

**`q` narrows the population, not the page.** The search runs against the whole
authorized register through the search projection, and the count beside the box
is the count of that population — not of the twenty-five rows that happen to be
rendered (brief 9).

**Everything intersects.** A query and three structured filters mean all four at
once. Filters do not widen each other, and the search does not widen them.
"""

from __future__ import annotations

import datetime
import html
from urllib.parse import parse_qs

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.enums import Visibility
from app.matters.closure_services import close_matter
from app.matters.enums import MatterOrigin, RecordMode
from app.search.indexing import refresh_matters
from app.search.models import SearchDocument
from app.search.services import matching_matter_ids, search_matters
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")
CHOOSER = reverse("matters:organisation_choices")


def indexed(matter):
    """Project one Matter into the search index, the way a save would."""
    from app.search.indexing import indexable_matters

    refresh_matters(indexable_matters().filter(pk=matter.pk))
    return matter


def titles_on(response) -> list[str]:
    return [matter.title for matter in response.context["page"].object_list]


def total_of(response) -> int:
    return response.context["total"]


# ---------------------------------------------------------------------------
# The projection is reused, not reimplemented
# ---------------------------------------------------------------------------


def test_the_register_searches_through_the_existing_projection(specialist):
    """One search implementation, not two.

    A second full-text system over the same Matters would be a second opinion
    about what a word means, and the two would drift (brief 8).
    """
    wanted = indexed(factories.MatterFactory(title="Pakendiseaduse muutmise eelnõu"))
    indexed(factories.MatterFactory(title="Töölepingu seaduse muudatused"))

    ids = list(matching_matter_ids(query="pakendiseaduse", user=specialist))
    assert [row["matter_id"] for row in ids] == [wanted.pk]


def test_the_search_costs_one_statement(specialist, django_assert_num_queries):
    """Composed into a subquery rather than iterated in Python.

    A keystroke over a corpus-scale register must not become a pass over
    thousands of rows, so the projection lookup and the register query have to
    reach the database together (brief 14).
    """
    from app.matters.models import Matter

    indexed(factories.MatterFactory(title="Pakendiseaduse muutmise eelnõu"))
    narrowed = Matter.objects.filter(
        pk__in=matching_matter_ids(query="pakendiseaduse", user=specialist)
    )

    with django_assert_num_queries(1):
        assert len(list(narrowed)) == 1


def test_a_reference_finds_its_own_file(signed_in, specialist):
    """`2026_123` means "open that file", typed into the register too."""
    wanted = indexed(factories.MatterFactory(reference_year=2026, reference_number=123))
    indexed(factories.MatterFactory(reference_year=2026, reference_number=124))

    response = signed_in.get(REGISTER, {"q": "2026_123", "olek": "koik"})
    assert titles_on(response) == [wanted.title]


def test_the_free_text_area_is_findable(signed_in, specialist):
    """`policy_area_other` rides in the alias column with the other names.

    Descriptive metadata somebody typed, searchable like the taxonomy names
    beside it — and still not a PolicyArea (brief 20).
    """
    wanted = indexed(
        factories.MatterFactory(title="Nimetu teema", policy_area_other="Kosmoseõigus")
    )

    response = signed_in.get(REGISTER, {"q": "Kosmoseõigus", "olek": "koik"})
    assert titles_on(response) == [wanted.title]


# ---------------------------------------------------------------------------
# What the search does to the register
# ---------------------------------------------------------------------------


def test_the_search_narrows_the_whole_population_not_the_rendered_page(signed_in):
    """Thirty matches, one page. The count must still say thirty (brief 9)."""
    for index in range(30):
        indexed(factories.MatterFactory(title=f"Pakendiseaduse säte {index}"))
    indexed(factories.MatterFactory(title="Midagi muud"))

    response = signed_in.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik"})
    assert total_of(response) == 30
    # Twelve rows a page since the v2 rebuild, and the count still says thirty:
    # `?q=` narrows the whole population, never the rendered page
    # (02-EKRAANID §C).
    assert len(titles_on(response)) == 12


def test_pagination_survives_a_search(signed_in):
    for index in range(30):
        indexed(factories.MatterFactory(title=f"Pakendiseaduse säte {index}"))

    second = signed_in.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik", "leht": "2"})
    assert total_of(second) == 30
    assert len(titles_on(second)) == 12

    third = signed_in.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik", "leht": "3"})
    assert len(titles_on(third)) == 6

    # And the size control pages the same population rather than a new one.
    whole = signed_in.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik", "kaupa": "koik"})
    assert total_of(whole) == 30
    assert len(titles_on(whole)) == 30


def test_an_empty_query_is_the_whole_register(signed_in):
    indexed(factories.MatterFactory(title="Esimene"))
    indexed(factories.MatterFactory(title="Teine"))

    assert total_of(signed_in.get(REGISTER, {"q": "   ", "olek": "koik"})) == 2
    assert total_of(signed_in.get(REGISTER, {"olek": "koik"})) == 2


def test_a_query_and_a_filter_intersect(signed_in, specialist):
    """`q=pakend` + `aasta=2024` means both, never either (brief 10)."""
    wanted = indexed(
        factories.MatterFactory(
            title="Pakendiseadus 2024",
            origin=MatterOrigin.LEGACY_IMPORT,
            reporting_year=2024,
        )
    )
    indexed(
        factories.MatterFactory(
            title="Pakendiseadus 2019",
            origin=MatterOrigin.LEGACY_IMPORT,
            reporting_year=2019,
        )
    )
    indexed(
        factories.MatterFactory(
            title="Töölepinguseadus 2024",
            origin=MatterOrigin.LEGACY_IMPORT,
            reporting_year=2024,
        )
    )

    response = signed_in.get(REGISTER, {"q": "pakendiseadus", "aasta": "2024", "olek": "koik"})
    assert titles_on(response) == [wanted.title]


def test_a_restricted_matter_reaches_a_readers_search_and_never_an_outsiders(
    client, reader, administrator, specialist
):
    """The count leaks existence as surely as the title would (brief 16).

    Since docs/adr/0181 a READER finds and counts the restricted Matter as the
    owner does; an administrator without a grant finds and counts nothing.
    """
    indexed(factories.MatterFactory(title="Pakendiseaduse avalik osa", owner=specialist))
    indexed(
        factories.MatterFactory(
            title="Pakendiseaduse piiratud osa",
            owner=specialist,
            visibility=Visibility.RESTRICTED,
        )
    )

    client.force_login(reader)
    response = client.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik"})
    assert total_of(response) == 2
    assert "piiratud" in " ".join(titles_on(response)).lower()

    client.force_login(administrator)
    response = client.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik"})
    assert total_of(response) == 0
    assert titles_on(response) == []


def test_the_search_box_carries_the_other_filters(signed_in):
    """Typing must not silently widen a population somebody already narrowed."""
    response = signed_in.get(REGISTER, {"q": "pakend", "aasta": "2024", "olek": "arhiiv"})
    carried = dict(response.context["carried_params"])
    assert carried["aasta"] == "2024"
    assert carried["olek"] == "arhiiv"
    assert "q" not in carried


# ---------------------------------------------------------------------------
# The HTMX fragment
# ---------------------------------------------------------------------------


def test_an_htmx_request_gets_the_results_block(signed_in):
    indexed(factories.MatterFactory(title="Pakendiseaduse eelnõu"))
    response = signed_in.get(REGISTER, {"q": "pakendiseaduse"}, headers={"HX-Request": "true"})

    body = response.content.decode()
    assert 'id="teemad-tulemused"' in body
    # The fragment, not the page: no shell, and above all no second search box
    # to steal the caret from the one being typed into.
    assert "<html" not in body
    assert 'id="teemad-otsing"' not in body


def test_a_history_restore_gets_the_whole_page(signed_in):
    """HTMX asks for the document when its history cache has expired.

    Answering that with a fragment replaces the page with a bare table
    (brief 7).
    """
    response = signed_in.get(
        REGISTER,
        {"q": "pakend"},
        headers={"HX-Request": "true", "HX-History-Restore-Request": "true"},
    )
    assert 'id="teemad-otsing"' in response.content.decode()


def test_an_ordinary_request_gets_the_whole_page(signed_in):
    body = signed_in.get(REGISTER).content.decode()
    assert 'id="teemad-otsing"' in body
    assert 'id="teemad-tulemused"' in body


# ---------------------------------------------------------------------------
# Chips
# ---------------------------------------------------------------------------


def test_a_query_renders_a_removable_chip(signed_in):
    indexed(factories.MatterFactory(title="Pakendiseaduse eelnõu"))
    response = signed_in.get(REGISTER, {"q": "pakendiseaduse"})

    body = response.content.decode()
    assert "Otsing:" in body
    assert response.context["has_any_filter"] is True


def test_clearing_everything_returns_to_the_bare_register(signed_in, specialist):
    response = signed_in.get(
        REGISTER,
        {
            "q": "pakend",
            "aasta": "2024",
            "vastutaja": str(specialist.pk),
            "saabus_alates": "2024-01-01",
        },
    )
    assert response.context["cleared_query"] == ""


def test_one_chip_removes_only_itself(signed_in, specialist):
    response = signed_in.get(REGISTER, {"aasta": "2024", "vastutaja": str(specialist.pk)})
    chips = {chip["name"]: chip["remove_query"] for chip in response.context["active_filters"]}

    assert "aasta" not in chips["aasta"]
    assert "vastutaja" in chips["aasta"]


def test_the_search_chip_removes_only_the_search_word(signed_in, specialist):
    """R2-04. `Otsing: eelnõu ×` is a chip, not `Tühjenda kõik` in disguise.

    It carried `cleared_query` — the address that drops every dimension at once
    — so removing the word the reader had searched for also silently dropped
    `Hetkeseis`, `Vastutaja`, the sort and every other filter, leaving only the
    page size. The sibling chips beside it removed only themselves the whole
    time, which is what made the behaviour impossible to predict from the row.
    """
    response = signed_in.get(
        REGISTER,
        {
            "q": "eelnõu",
            "hetkeseis": "menetluses",
            "vastutaja": str(specialist.pk),
            "aasta": "2024",
            "jarjestus": "kuupaev_asc",
            "kaupa": "30",
        },
    )

    remaining = parse_qs(response.context["cleared_search_query"])

    # The one thing the click promised to remove.
    assert "q" not in remaining
    # Everything it did not.
    assert remaining["hetkeseis"] == ["menetluses"]
    assert remaining["vastutaja"] == [str(specialist.pk)]
    assert remaining["aasta"] == ["2024"]
    assert remaining["jarjestus"] == ["kuupaev_asc"]
    assert remaining["kaupa"] == ["30"]

    # And the chip in the page actually points at it. Asserting only the
    # context would leave the template free to go back to `cleared_query`
    # with every test still green — which is the shape the bug had.
    body = response.content.decode()
    chip = body.split('<span class="filterchip__label">Otsing:</span>')[0]
    href = chip.rsplit('<a class="filterchip" href="?', 1)[1].split('"', 1)[0]
    assert parse_qs(html.unescape(href)) == remaining


def test_the_search_chip_and_clear_everything_are_no_longer_the_same_address(signed_in, specialist):
    """The two controls sit in the same row and must not do the same thing."""
    response = signed_in.get(REGISTER, {"q": "eelnõu", "vastutaja": str(specialist.pk)})

    assert response.context["cleared_search_query"] != response.context["cleared_query"]
    assert "vastutaja" in response.context["cleared_search_query"]
    assert "vastutaja" not in response.context["cleared_query"]


def test_removing_the_search_word_forgets_the_page_number(signed_in, specialist):
    """Like every other filter change: a wider population renumbers the pages."""
    response = signed_in.get(
        REGISTER, {"q": "eelnõu", "vastutaja": str(specialist.pk), "leht": "4"}
    )

    assert "leht" not in parse_qs(response.context["cleared_search_query"])


def test_a_closed_matter_stays_findable_under_the_olek_contract(signed_in, specialist):
    """R2-05, and the parameter it turns on.

    QA reported that a closed Matter could not be found by title or reference,
    using `?status=koik` and `?status=suletud`. The register's status parameter
    is `?olek=`; `?status=` is not a parameter at all, so those addresses were
    the *default* register — `olek=avatud` — which of course excludes a Matter
    that has just been closed.

    Searched through the same closure path the application uses, with no
    rebuild in between, the projection keeps the row and every surface still
    returns it. The alleged defect was the harness, and this test exists so the
    contract that falsified it cannot be changed by accident.
    """
    matter = indexed(
        factories.MatterFactory(
            title="Kvanttehnoloogia eelnõu ainulaadne pealkiri",
            owner=specialist,
            reference_year=2026,
            reference_number=777,
        )
    )
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=specialist, reason="QA")

    # The projection survives closure: same row, same version, same text.
    row = SearchDocument.objects.get(matter=matter, source_kind="MATTER")
    assert row.title == "Kvanttehnoloogia eelnõu ainulaadne pealkiri"
    assert "2026_777" in row.identifiers

    # The search service underneath, by title and by reference.
    assert [r.matter.pk for r in search_matters(query=matter.title, user=specialist)] == [matter.pk]
    assert [row["matter_id"] for row in matching_matter_ids(query="2026_777", user=specialist)] == [
        matter.pk
    ]

    # And the register above it, both ways of asking for a closed Matter.
    for status in ("koik", "suletud"):
        for term in (matter.title, "2026_777"):
            assert total_of(signed_in.get(REGISTER, {"q": term, "olek": status})) == 1, (
                status,
                term,
            )


def test_status_is_not_the_registers_status_parameter(signed_in, specialist):
    """The other half of R2-05's falsification, kept honest.

    If `?status=` ever started narrowing the register, the reasoning above
    would stop holding and this test would be the one that said so.
    """
    matter = indexed(factories.MatterFactory(title="Suletud teema otsingu näide", owner=specialist))
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=specialist, reason="QA")

    # `?status=` is ignored, so this is the default register: open Matters only.
    assert total_of(signed_in.get(REGISTER, {"q": matter.title, "status": "koik"})) == 0
    # The real parameter finds it.
    assert total_of(signed_in.get(REGISTER, {"q": matter.title, "olek": "koik"})) == 1


def test_a_chip_shows_a_name_rather_than_a_key(signed_in, specialist):
    organisation = factories.OrganisationFactory(name="Näidisministeerium")
    response = signed_in.get(REGISTER, {"asutus": str(organisation.pk)})

    values = {chip["name"]: chip["value"] for chip in response.context["active_filters"]}
    assert values["asutus"] == "Näidisministeerium"


def test_a_date_chip_reads_the_way_estonians_write_dates(signed_in):
    """`7.3.2024`, whichever way the parameter arrived.

    Both spellings are asserted because both reach this view: the control now
    submits Estonian, and every link written before it carries ISO
    (app/core/dates.py).
    """
    for arrived_as in ("2024-03-07", "7.3.2024", "07.03.2024"):
        response = signed_in.get(REGISTER, {"saabus_alates": arrived_as})
        values = {chip["name"]: chip["value"] for chip in response.context["active_filters"]}
        assert values["saabus_alates"] == "7.3.2024", arrived_as


# ---------------------------------------------------------------------------
# Täpsem otsing: the structured dimensions
# ---------------------------------------------------------------------------


def test_the_received_date_range_includes_both_ends(signed_in):
    """01.01–31.01 means January, including the 31st (brief 11C)."""
    first = factories.MatterFactory(title="Esimene", received_date=datetime.date(2024, 1, 1))
    last = factories.MatterFactory(title="Viimane", received_date=datetime.date(2024, 1, 31))
    factories.MatterFactory(title="Enne", received_date=datetime.date(2023, 12, 31))
    factories.MatterFactory(title="Pärast", received_date=datetime.date(2024, 2, 1))

    response = signed_in.get(
        REGISTER,
        {"saabus_alates": "2024-01-01", "saabus_kuni": "2024-01-31", "olek": "koik"},
    )
    assert set(titles_on(response)) == {first.title, last.title}


def test_an_open_ended_range_is_allowed(signed_in):
    recent = factories.MatterFactory(title="Hiljutine", received_date=datetime.date(2024, 6, 1))
    factories.MatterFactory(title="Vana", received_date=datetime.date(2019, 6, 1))

    response = signed_in.get(REGISTER, {"saabus_alates": "2024-01-01", "olek": "koik"})
    assert titles_on(response) == [recent.title]


def test_the_deadline_range_narrows_its_own_column(signed_in):
    wanted = factories.MatterFactory(
        title="Tähtajaga",
        received_date=datetime.date(2019, 1, 1),
        response_deadline=datetime.date(2024, 5, 5),
    )
    factories.MatterFactory(
        title="Teise tähtajaga",
        received_date=datetime.date(2024, 5, 5),
        response_deadline=datetime.date(2019, 1, 1),
    )

    response = signed_in.get(
        REGISTER,
        {"tahtaeg_alates": "2024-01-01", "tahtaeg_kuni": "2024-12-31", "olek": "koik"},
    )
    assert titles_on(response) == [wanted.title]


def test_an_unreadable_date_empties_the_list(signed_in):
    """Rather than being ignored under a chip claiming it applied."""
    factories.MatterFactory(received_date=datetime.date(2024, 1, 1))
    response = signed_in.get(REGISTER, {"saabus_alates": "31.02.2024", "olek": "koik"})
    assert total_of(response) == 0


def test_the_organisation_convenience_filter_matches_either_direction(signed_in):
    """`asutus` asks "was this body involved at all" (brief 11F)."""
    ministry = factories.OrganisationFactory(name="Näidisministeerium")
    other = factories.OrganisationFactory(name="Muu asutus")

    sent = factories.MatterFactory(title="Nemad saatsid", source_organisations=[ministry])
    answered = factories.MatterFactory(title="Meie vastasime", addressee_organisation=ministry)
    factories.MatterFactory(title="Kõrvaline", source_organisations=[other])

    response = signed_in.get(REGISTER, {"asutus": str(ministry.pk), "olek": "koik"})
    assert set(titles_on(response)) == {sent.title, answered.title}


def test_the_convenience_filter_does_not_replace_the_precise_ones(signed_in):
    """Both directions stay separately askable, and stay separately stored."""
    ministry = factories.OrganisationFactory(name="Näidisministeerium")
    sent = factories.MatterFactory(title="Nemad saatsid", source_organisations=[ministry])
    answered = factories.MatterFactory(title="Meie vastasime", addressee_organisation=ministry)

    by_sender = signed_in.get(REGISTER, {"saatja": str(ministry.pk), "olek": "koik"})
    by_addressee = signed_in.get(REGISTER, {"adressaat": str(ministry.pk), "olek": "koik"})

    assert titles_on(by_sender) == [sent.title]
    assert titles_on(by_addressee) == [answered.title]

    sent.refresh_from_db()
    answered.refresh_from_db()
    assert sent.addressee_organisation_id is None
    assert not answered.source_organisations.exists()


def test_a_malformed_organisation_id_empties_rather_than_crashes(signed_in):
    factories.MatterFactory()
    assert total_of(signed_in.get(REGISTER, {"asutus": "mitte-uuid", "olek": "koik"})) == 0


def test_the_materials_filter_asks_about_files(signed_in, specialist):
    with_file = factories.MatterFactory(title="Failiga")
    factories.DocumentFactory(matter=with_file)
    without = factories.MatterFactory(title="Failita")

    present = signed_in.get(REGISTER, {"materjalid": "on", "olek": "koik"})
    absent = signed_in.get(REGISTER, {"materjalid": "puudub", "olek": "koik"})

    assert titles_on(present) == [with_file.title]
    assert titles_on(absent) == [without.title]


def test_a_restricted_document_counts_as_material_for_a_reader_and_nothing_for_an_outsider(
    client, specialist, reader, administrator
):
    """A document can be marked restricted below its Matter (brief 2).

    It used to count as no material for a READER; since docs/adr/0181 the
    READER may open it, so it counts; an administrator without a grant lists
    the Matter under neither filter.
    """
    matter = factories.MatterFactory(title="Nähtav teema", owner=specialist)
    factories.DocumentFactory(matter=matter, visibility_override=Visibility.RESTRICTED)

    client.force_login(reader)
    present = client.get(REGISTER, {"materjalid": "on", "olek": "koik"})
    absent = client.get(REGISTER, {"materjalid": "puudub", "olek": "koik"})

    assert titles_on(present) == [matter.title]
    assert titles_on(absent) == []

    client.force_login(administrator)
    for value in ("on", "puudub"):
        response = client.get(REGISTER, {"materjalid": value, "olek": "koik"})
        assert titles_on(response) == [], value


def test_an_unknown_materials_value_empties_the_list(signed_in):
    factories.MatterFactory()
    assert total_of(signed_in.get(REGISTER, {"materjalid": "vahest", "olek": "koik"})) == 0


def test_the_register_scope_segments_mean_what_they_say(signed_in):
    """ARCHIVE is a record mode, not "old" (brief 11A)."""
    active = factories.MatterFactory(title="Aktiivne", is_open=True)
    # `matters_closure_fields_consistent`: a closed Matter carries the *reason*
    # it closed and the moment it did. The database refuses a bare
    # `is_open=False`, which is the point of the constraint.
    closed = factories.MatterFactory(
        title="Suletud",
        is_open=False,
        closed_at=timezone.now(),
        disposition=Disposition.COMPLETED,
    )
    archived = factories.ArchiveMatterFactory(
        title="Arhiivis",
        is_open=False,
        closed_at=timezone.now(),
        disposition=Disposition.COMPLETED,
    )

    assert titles_on(signed_in.get(REGISTER, {"olek": "avatud"})) == [active.title]
    assert set(titles_on(signed_in.get(REGISTER, {"olek": "suletud"}))) == {
        closed.title,
        archived.title,
    }
    assert titles_on(signed_in.get(REGISTER, {"olek": "arhiiv"})) == [archived.title]
    assert total_of(signed_in.get(REGISTER, {"olek": "koik"})) == 3

    archived.refresh_from_db()
    assert archived.record_mode == RecordMode.ARCHIVE


def test_each_segment_counts_the_matters_its_list_shows(client, reader):
    """The three chip counts are one aggregate, so they must count Matters, not join rows.

    The scope joins the collaborators table, and a Matter with three
    collaborators is three rows there. Each chip's number is checked against
    the list the chip opens, for a reader whose scope carries that join.
    """
    colleagues = [factories.UserFactory() for _ in range(3)]
    shared = factories.MatterFactory(title="Jagatud", is_open=True)
    shared.collaborators.set(colleagues)
    factories.MatterFactory(title="Teine avatud", is_open=True)
    factories.ArchiveMatterFactory(
        title="Arhiivis", is_open=False, closed_at=timezone.now(), disposition=Disposition.COMPLETED
    )
    client.force_login(reader)

    options = client.get(REGISTER).context["status_options"]
    counts = {option["key"]: option["count"] for option in options}

    for key in ("avatud", "suletud", "koik"):
        assert counts[key] == total_of(client.get(REGISTER, {"olek": key})), key
    # «Arhiiv» is no longer a status tab (UI-06); `?olek=arhiiv` still answers.
    assert counts == {"avatud": 2, "suletud": 1, "koik": 3}
    assert total_of(client.get(REGISTER, {"olek": "arhiiv"})) == 1


# ---------------------------------------------------------------------------
# The organisation chooser
# ---------------------------------------------------------------------------


def test_the_chooser_finds_a_body_by_name(signed_in):
    factories.OrganisationFactory(name="Kliimaministeerium")
    factories.OrganisationFactory(name="Rahandusministeerium")

    response = signed_in.get(CHOOSER, {"vali": "asutus", "asutus_otsing": "kliima"})
    names = [row.name for row in response.context["organisation_options"]]
    assert names == ["Kliimaministeerium"]


def test_the_chooser_finds_a_body_by_its_recorded_alias(signed_in):
    """Aliases are reviewed data, so using them is not fuzzy matching."""
    from app.organisations.models import OrganisationAlias

    ministry = factories.OrganisationFactory(name="Majandus- ja Kommunikatsiooniministeerium")
    OrganisationAlias.objects.create(organisation=ministry, alias="MKM")

    response = signed_in.get(CHOOSER, {"vali": "asutus", "asutus_otsing": "MKM"})
    assert [row.name for row in response.context["organisation_options"]] == [ministry.name]


def test_the_chooser_keeps_showing_what_is_already_chosen(signed_in):
    """Searching for something else must not silently drop an applied filter."""
    chosen = factories.OrganisationFactory(name="Kliimaministeerium")
    factories.OrganisationFactory(name="Rahandusministeerium")

    response = signed_in.get(
        CHOOSER, {"vali": "asutus", "asutus_otsing": "rahandus", "asutus": str(chosen.pk)}
    )
    assert response.context["chosen_organisation"] == chosen
    assert chosen.name in response.content.decode()


def test_the_chooser_carries_no_counts_and_no_usage_order(signed_in):
    """Either would make the list a statement about restricted work (brief 13)."""
    busy = factories.OrganisationFactory(name="Üliaktiivne asutus")
    quiet = factories.OrganisationFactory(name="Aeg-ajalt kirjutav asutus")
    for _ in range(5):
        factories.MatterFactory(source_organisations=[busy], visibility=Visibility.RESTRICTED)

    response = signed_in.get(CHOOSER, {"vali": "asutus"})
    names = [row.name for row in response.context["organisation_options"]]
    assert names == sorted(names)
    assert names.index(quiet.name) < names.index(busy.name)


def test_the_chooser_refuses_a_field_it_does_not_offer(signed_in):
    """A parameter outside the mapping is a 404, not a name echoed into HTML."""
    assert signed_in.get(CHOOSER, {"vali": "<script>"}).status_code == 404


def test_the_chooser_requires_a_signed_in_reader(client):
    response = client.get(CHOOSER, {"vali": "asutus"})
    assert response.status_code in {302, 403}


# ---------------------------------------------------------------------------
# Cost
# ---------------------------------------------------------------------------


def test_a_page_of_results_does_not_cost_a_query_per_row(signed_in, django_assert_max_num_queries):
    """A daily-use page. A keystroke must not scale with the register (brief 14)."""
    for index in range(25):
        matter = factories.MatterFactory(
            title=f"Pakendiseaduse säte {index}",
            source_organisations=[factories.OrganisationFactory()],
            addressee_organisation=factories.OrganisationFactory(),
        )
        matter.policy_areas.add(factories.PolicyAreaFactory())
        indexed(matter)

    # 26 rather than 25 since AUTH-003. The open-action prefetch is scoped now
    # — a `Järgmiseks` can be restricted below its Matter, and unscoped it
    # printed a restricted step onto rows anybody could read — which costs one
    # break-glass lookup for the page.
    #
    # 32 rather than 26 since the saved-view chips: four counts, one shared
    # break-glass lookup for all of them, and one read of who a row may be
    # handed to. Each of those is a promise the strip makes about the list
    # behind it, and the alternative to counting is a chip that shows a number
    # it did not measure (app/matters/register_filters.py, `saved_views`).
    #
    # Constant, which is the only thing this test is about. Measured at 10, 25
    # and 60 rows the page issues 32 queries every time: the property is that a
    # keystroke does not scale with the register, and it still does not. A
    # keystroke pays none of the six either — the chips sit outside the results
    # region HTMX swaps, and the fragment branch returns before they are built.
    # 37 rather than 32 since the Arvamused section moved onto this page: the
    # bounded opinion rows with their recipient prefetch (three), the real total
    # beside them (one), and the Saadetud tab's figure (one). Five, and all five
    # constant — none of them touches a Matter, so the property this test is
    # about is untouched.
    #
    # A keystroke still pays none of them. The section is composed after the
    # fragment branch has already returned, which
    # `tests/test_arvamused_under_teemad.py` asserts rather than assumes
    # (docs/adr/0047).
    #
    # 38 rather than 37 since ADR 0056: a specialist may now read the archive,
    # so the section pays the sixth query ADR 0047 already wrote down for a
    # reader who may — the Arhiivikirjad tab's figure. Constant like the other five.
    #
    # 32 rather than 38 since PERF-01. Every number above was measured while
    # `visible_to` asked who the reader was on every read; it now asks once per
    # request, and a page that resolves several populations stopped paying for
    # each of them. Re-measured at 26, and the constancy this test is actually
    # about is unchanged — it is still the same count whatever the register
    # holds.
    #
    # 34 rather than 33 since ADR 0289: the «Failid teemata» tab's figure, one
    # count of its own table. Constant like the other tabs' figures.
    with django_assert_max_num_queries(34):
        response = signed_in.get(REGISTER, {"q": "pakendiseaduse", "olek": "koik"})
    assert total_of(response) == 25


def test_the_search_index_is_not_consulted_when_nothing_was_typed(signed_in):
    """No query, no projection join — the register stays what it was."""
    indexed(factories.MatterFactory(title="Ükskõik"))
    assert SearchDocument.objects.exists()

    response = signed_in.get(REGISTER, {"olek": "koik"})
    assert response.context["query"] == ""


def test_the_choosers_own_search_text_is_not_a_filter(signed_in):
    """It narrows a list of options, not the register.

    The chooser's search box sits inside the Täpsem otsing form, so submitting
    the form carries whatever was typed into it. That text must not survive into
    a shared link, and `Tühjenda kõik` must not leave it behind looking like a
    filter that is still applied (brief 12, 13).
    """
    factories.MatterFactory(title="Ükskõik")
    response = signed_in.get(REGISTER, {"olek": "koik", "asutus_otsing": "kliima", "aasta": "2024"})

    assert response.context["cleared_query"] == ""
    assert "asutus_otsing" not in dict(response.context["carried_params"])
    # And it narrows nothing: the register is unchanged by it.
    assert total_of(signed_in.get(REGISTER, {"olek": "koik", "asutus_otsing": "kliima"})) == 1


def test_a_keystroke_costs_less_than_a_full_page(signed_in):
    """The fragment does not pay for selects it does not contain (brief 14).

    Measured as a *comparison* rather than against a fixed budget. An absolute
    number here would pin whatever the register happens to cost today and fail
    for reasons that have nothing to do with this rule; the claim being made is
    that a keystroke is cheaper than a page load, and that is what is asserted.
    """
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    for index in range(10):
        indexed(factories.MatterFactory(title=f"Pakendiseaduse säte {index}"))
    for _ in range(30):
        factories.OrganisationFactory()

    query = {"q": "pakendiseaduse", "olek": "koik"}

    with CaptureQueriesContext(connection) as page_load:
        full = signed_in.get(REGISTER, query)
    assert "organisation_options" in full.context

    with CaptureQueriesContext(connection) as keystroke:
        fragment = signed_in.get(REGISTER, query, headers={"HX-Request": "true"})

    assert fragment.status_code == 200
    assert len(keystroke) < len(page_load), (len(keystroke), len(page_load))


@pytest.mark.parametrize("parameter", ["vastutaja", "saatja", "adressaat", "asutus"])
def test_a_malformed_id_in_any_organisation_or_person_filter_is_survivable(signed_in, parameter):
    """The 500 that hid behind the `puudub` sentinel.

    Filtering already parsed the UUID before querying, so the *population* was
    safe. Rendering the chip that describes the filter did not:
    `Model.objects.filter(pk="mitte-uuid")` is a ValidationError from the field,
    not an empty result, and it took the whole register page down. Found on
    `?asutus=`, fixed for all four.
    """
    factories.MatterFactory()
    response = signed_in.get(REGISTER, {parameter: "mitte-uuid", "olek": "koik"})

    assert response.status_code == 200
    assert total_of(response) == 0
    # The chip is honest about it rather than inventing a name.
    values = {chip["name"]: chip["value"] for chip in response.context["active_filters"]}
    assert values[parameter] == "mitte-uuid"


# -- the Aasta box, and what it cannot read (QA-07, 2026-09-12) --------------
#
# Ported from the adversarial QA round. `?aasta=2020-2026` returned the range;
# `?aasta=2020–2026`, the same range with the dash a word processor substitutes
# while you type, emptied the register and was reported as «Selle filtriga
# teemasid ei leitud» — a filter that never ran, presented as an answer about
# the work. A lawyer checking whether anything is outstanding was told there was
# nothing.


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2014", "\u2212"])
def test_a_year_range_means_the_same_range_whichever_dash_was_typed(signed_in, specialist, dash):
    """Hyphen-minus, en dash, em dash, true minus: one range."""
    factories.MatterFactory(
        owner=specialist,
        title="Pakendiseadus 2024",
        reporting_year=2024,
        origin=MatterOrigin.LEGACY_IMPORT,
    )
    factories.MatterFactory(
        owner=specialist,
        title="Vana teema 2015",
        reporting_year=2015,
        origin=MatterOrigin.LEGACY_IMPORT,
    )

    response = signed_in.get(REGISTER, {"aasta": f"2020{dash}2026", "olek": "koik"})

    titles = {matter.title for matter in response.context["page"].object_list}
    assert titles == {"Pakendiseadus 2024"}
    assert not response.context["filters"]["aasta_viga"]


def test_whitespace_around_a_year_range_is_not_a_syntax_error(signed_in, specialist):
    """A pasted range brings its spaces with it."""
    factories.MatterFactory(
        owner=specialist,
        title="Pakendiseadus 2024",
        reporting_year=2024,
        origin=MatterOrigin.LEGACY_IMPORT,
    )

    response = signed_in.get(REGISTER, {"aasta": " 2020 – 2026 ", "olek": "koik"})

    assert [m.title for m in response.context["page"].object_list] == ["Pakendiseadus 2024"]
    assert not response.context["filters"]["aasta_viga"]


@pytest.mark.parametrize("typed", ["2026/2026", "eelmine aasta", "2O24", "2020-2021-2022", ""])
def test_a_year_the_box_cannot_read_is_not_reported_as_a_result(signed_in, specialist, typed):
    """An unreadable filter says it is unreadable, and does not claim a count.

    The list still empties — a chip reading «2O24» above the whole register would
    be a lie the reader has no way to catch — but the page no longer presents
    that emptiness as an answer about the work.
    """
    factories.MatterFactory(
        owner=specialist,
        title="Pakendiseadus 2024",
        reporting_year=2024,
        origin=MatterOrigin.LEGACY_IMPORT,
    )

    response = signed_in.get(REGISTER, {"aasta": typed, "olek": "koik"})
    body = response.content.decode()

    if not typed:
        # An empty box is a cleared filter, not a bad one.
        assert not response.context["filters"]["aasta_viga"]
        assert "Pakendiseadus 2024" in body
        return

    assert response.context["filters"]["aasta_viga"]
    assert "Selle filtriga teemasid ei leitud" not in body
    assert "Aastat ei saanud lugeda" in body
    # And it says what it does accept, so the sentence is actionable.
    assert "2020-2026" in body


def test_the_word_for_the_unknown_bucket_is_still_read(signed_in, specialist):
    """`teadmata` is a value, not a typo, and must not be reported as one."""
    factories.MatterFactory(
        owner=specialist, title="Aastata teema", reporting_year=None, origin=MatterOrigin.NATIVE
    )

    response = signed_in.get(REGISTER, {"aasta": "teadmata", "olek": "koik"})

    assert [m.title for m in response.context["page"].object_list] == ["Aastata teema"]
    assert not response.context["filters"]["aasta_viga"]


def test_a_reversed_range_is_unreadable_rather_than_silently_empty(signed_in, specialist):
    """`2026-2020` is not a span, and the box says so instead of showing nothing."""
    factories.MatterFactory(
        owner=specialist,
        title="Pakendiseadus 2024",
        reporting_year=2024,
        origin=MatterOrigin.LEGACY_IMPORT,
    )

    response = signed_in.get(REGISTER, {"aasta": "2026-2020", "olek": "koik"})

    assert response.context["filters"]["aasta_viga"]
    assert "Selle filtriga teemasid ei leitud" not in response.content.decode()


def test_the_reader_is_the_same_one_the_filter_uses(specialist):
    """One parser, so the message about the filter cannot disagree with it."""
    from app.matters.register_filters import read_reporting_year

    assert read_reporting_year("2026") == (2026, 2026)
    assert read_reporting_year("2020–2026") == (2020, 2026)
    assert read_reporting_year(" 2020 - 2026 ") == (2020, 2026)
    assert read_reporting_year("2026-2020") is None
    assert read_reporting_year("eelmine aasta") is None
    assert read_reporting_year("") is None


# ---------------------------------------------------------------------------
# Websearch syntax is obeyed by every tier (E-01)
# ---------------------------------------------------------------------------


def test_an_excluded_word_is_never_matched_back_in(signed_in, specialist):
    """``alfa -beeta`` excludes «Alfa beeta» from every surface.

    The title-phrase tier read the query through `phraseto_tsquery`, which drops
    the minus, and the fuzzy tier through trigram similarity, which never sees
    it: the title containing the excluded word came first, as «pealkirja fraas»,
    on /otsing/, in the header suggestions and on /teemad/?q=.
    """
    import json

    from app.search.services import search

    excluded = indexed(factories.MatterFactory(title="Alfa beeta"))
    wanted = indexed(factories.MatterFactory(title="Alfa gamma"))

    assert [
        result.matter.pk for result in search_matters(query="alfa -beeta", user=specialist)
    ] == [wanted.pk]
    assert {result.matter.pk for result in search(query="alfa -beeta", user=specialist)} == {
        wanted.pk
    }

    payload = json.loads(signed_in.get(reverse("search:suggestions"), {"q": "alfa -beeta"}).content)
    assert [row["title"] for row in payload["results"]] == ["Alfa gamma"]

    response = signed_in.get(REGISTER, {"q": "alfa -beeta", "olek": "koik"})
    assert titles_on(response) == ["Alfa gamma"]

    # A quoted phrase still finds exactly its title, first, as a title phrase.
    quoted = search_matters(query='"alfa beeta"', user=specialist)
    assert [result.matter.pk for result in quoted] == [excluded.pk]

    # **In another inflection too** (V-04). The Estonian stemmer reads
    # `-teemad` as `teema`, which is what excludes «Alfa teema» from full text;
    # the `simple` word tier read the minus unstemmed and matched it back in, as
    # «sõnaotsing», everywhere the search answers.
    inflected = indexed(factories.MatterFactory(title="Alfa teema"))
    assert inflected.pk in {
        result.matter.pk for result in search_matters(query="alfa", user=specialist)
    }
    assert {
        result.matter.pk for result in search_matters(query="alfa -teemad", user=specialist)
    } == {wanted.pk, excluded.pk}
    assert inflected.pk not in {
        result.matter.pk for result in search(query="alfa -teemad", user=specialist)
    }
    payload = json.loads(
        signed_in.get(reverse("search:suggestions"), {"q": "alfa -teemad"}).content
    )
    assert "Alfa teema" not in [row["title"] for row in payload["results"]]
    response = signed_in.get(REGISTER, {"q": "alfa -teemad", "olek": "koik"})
    assert "Alfa teema" not in titles_on(response)

    # A minus inside quotes is part of the phrase, as `websearch_to_tsquery`
    # reads it (``"alfa -beeta"`` is ``'alfa' <-> 'beeta'``), so it excludes
    # nothing: the phrase still finds its title.
    assert excluded.pk in {
        result.matter.pk for result in search_matters(query='"alfa -beeta"', user=specialist)
    }


# ---------------------------------------------------------------------------
# A query the search refuses is said to be refused (E-07)
# ---------------------------------------------------------------------------


def test_an_overlong_query_is_refused_in_the_words_otsing_uses(signed_in):
    """Not «0 teemat … ei andnud tulemusi»: the query was never run."""
    from app.search.services import MAX_QUERY_CHARACTERS

    indexed(factories.MatterFactory(title="Pakendiseaduse eelnõu"))
    overlong = "pakendiseaduse " * 40
    assert len(overlong.strip()) > MAX_QUERY_CHARACTERS

    response = signed_in.get(REGISTER, {"q": overlong, "olek": "koik"})

    assert response.status_code == 200
    body = html.unescape(response.content.decode())
    assert "Otsingutekst on liiga pikk." in body
    assert "ei andnud selle filtriga tulemusi" not in body
    assert total_of(response) == 0
    # Nor is the refused text echoed back into the box as if it had been searched.
    assert response.context["query"] == ""
    # And the box lets one more in, so a pasted paragraph is refused, not cut.
    assert f'maxlength="{MAX_QUERY_CHARACTERS + 1}"' in body


def test_a_query_at_the_limit_is_still_searched(signed_in):
    from app.search.services import MAX_QUERY_CHARACTERS

    wanted = indexed(factories.MatterFactory(title="Pakendiseaduse eelnõu"))
    at_limit = ("pakendiseaduse " * 40)[:MAX_QUERY_CHARACTERS].strip()

    response = signed_in.get(REGISTER, {"q": at_limit, "olek": "koik"})

    assert "Otsingutekst on liiga pikk." not in html.unescape(response.content.decode())
    assert response.context["query"] == at_limit
    assert titles_on(response) == [wanted.title]

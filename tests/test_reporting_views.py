"""The Statistika surfaces: navigation, filters, lists and exports.

These go through the real views because that is where filter state, the shared
gate and the CSV headers actually live. What each number *means* is settled in
`test_reporting_metrics`; this file is about whether a person can reach it,
narrow it, share the URL and take the rows away.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.accounts.enums import AuthMode
from app.matters.models import Matter
from app.reporting.context import DEFAULT_PERIOD, parse_period, period_options
from tests.synthetic_statistics import RESTRICTED_ONLY_WORD

pytestmark = pytest.mark.django_db

TABS = (
    "/statistika/",
    "/statistika/teemad/",
    "/statistika/tegevus/",
    "/statistika/ajalooline/",
    "/statistika/andmekvaliteet/",
)


def csv_body(response) -> str:
    assert response.status_code == 200
    return b"".join(response.streaming_content).decode("utf-8-sig")


# ---------------------------------------------------------------------------
# Reaching it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", TABS)
def test_every_tab_renders(path, client, world):
    client.force_login(world.martin)
    response = client.get(path)
    assert response.status_code == 200
    assert "Statistika" in response.content.decode()


def test_statistika_is_in_the_main_navigation(client, world):
    client.force_login(world.martin)
    response = client.get("/statistika/")
    body = response.content.decode()
    assert 'href="/statistika/"' in body
    assert "Ülevaade" in body and "Minu asjad" in body and "Teemad" in body


def test_the_active_tab_is_marked_for_a_screen_reader(client, world):
    client.force_login(world.martin)
    body = client.get("/statistika/teemad/").content.decode()
    assert 'aria-current="page"' in body


def test_the_address_of_seis_opens_ulevaade_with_its_period_and_person(client, world):
    """«Seis» is no longer a tab (KO 29.12.2026); a kept link still opens what it held."""
    client.force_login(world.martin)
    seis = "/statistika/seis/"
    assert client.get(seis).url == "/statistika/"
    assert client.get(seis, {"periood": "kaesolev"}).url == "/statistika/?periood=kaesolev"
    assert client.get(seis, {"periood": "2025"}).url == "/statistika/?periood=aasta&aasta=2025"
    # A year Ülevaade cannot show is not carried.
    assert client.get(seis, {"periood": "2008"}).url == "/statistika/"
    # Ülevaade opens on the twelve months up to today; in January nothing else of
    # Martin's has arrived yet.
    Matter.objects.filter(pk=world.native_waiting.pk).update(received_date=world.today)
    person = client.get(seis, {"vastutaja": str(world.martin.pk)}, follow=True)
    assert person.context["jurist"] == f"u:{world.martin.pk}"
    assert person.context["side"]["people"].segments


def test_a_signed_out_reader_is_sent_to_sign_in(client, world):
    response = client.get("/statistika/")
    assert response.status_code == 302


def test_the_shared_gate_asks_for_a_persona_before_statistika(client, world, settings):
    """The shared password alone reads nothing; a persona comes first.

    This used to render the department's NORMAL figures to a session with no
    persona. Since docs/adr/0181 every Statistika page is `@login_required`: a
    persona-less session is sent to the persona chooser (an htmx request gets a
    401), and once somebody has said who is reading, the page renders that
    reader's figures — which, for every authorized reader, include the
    restricted Matter.
    """
    password = "seda-parooli-ei-ole-kusagil-mujal"  # noqa: S105
    settings.AUTH_MODE = AuthMode.SHARED_GATE
    settings.SHARED_GATE_PASSWORD = password
    settings.DEV_LOGIN_ENABLED = False
    settings.LOGIN_URL = "accounts:choose_persona"

    assert client.post(reverse("accounts:shared_gate"), {"password": password}).status_code == 302

    response = client.get("/statistika/teemad/", {"periood": "koik"})
    assert response.status_code == 302
    assert response.url.startswith(reverse("accounts:choose_persona"))
    body = response.content.decode()
    assert RESTRICTED_ONLY_WORD not in body
    assert world.native_open.title not in body

    htmx = client.get("/statistika/teemad/", {"periood": "koik"}, HTTP_HX_REQUEST="true")
    assert htmx.status_code == 401
    assert world.native_open.title not in htmx.content.decode()

    client.force_login(world.martin)
    entitled = client.get("/statistika/teemad/", {"periood": "koik"})
    assert entitled.status_code == 200
    figures = {card.key: card.value for card in entitled.context["cards"]}
    assert figures["ACTIVE_FULL_MATTERS"] == 6


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_the_default_period_is_the_current_year(world):
    period = parse_period("", world.today)
    assert period.key == DEFAULT_PERIOD
    assert period.start_year == period.end_year == world.today.year


def test_the_period_selector_offers_four_quick_filters(world):
    # One set on every tab since KO 18.12.2026 (ADR 0261).
    keys = [option.key for option in period_options(world.today)]
    assert keys == ["kaesolev", "12kuud", "viimased5", "koik"]


def test_an_explicit_year_in_the_url_is_honoured(world):
    period = parse_period(str(world.archive_year), world.today)
    assert period.start_year == period.end_year == world.archive_year


def test_an_unreadable_period_falls_back_rather_than_erroring(world):
    """A statistics URL is something people edit by hand and forward."""
    assert parse_period("eelmine-aasta", world.today).key == DEFAULT_PERIOD
    assert parse_period("2026-2020", world.today).key == DEFAULT_PERIOD


def test_filter_state_survives_in_the_url_and_in_the_chips(client, world):
    client.force_login(world.martin)
    response = client.get(
        "/statistika/teemad/", {"periood": "koik", "vastutaja": str(world.martin.pk)}
    )
    assert response.status_code == 200
    # The person is chosen on the filter bar, not repeated as a chip (KO 18.12.2026).
    assert response.context["chips"] == []
    bar = response.context["period_bar"]
    # First name, as the dropdown names him (QA naming decision; app.accounts.naming).
    assert bar.person_label == "Martin"
    # And «Kõik juristid» keeps the period while dropping the owner.
    assert bar.people[0].url == "?periood=koik"


def test_a_chip_shows_a_name_rather_than_a_key(client, world):
    client.force_login(world.martin)
    response = client.get("/statistika/teemad/", {"valdkond": "maksud"})
    chips = response.context["chips"]
    assert chips[0].value == "Maksud"


def test_changing_tab_keeps_every_filter(client, world):
    client.force_login(world.martin)
    response = client.get(
        "/statistika/tegevus/", {"periood": "koik", "vastutaja": str(world.martin.pk)}
    )
    body = response.content.decode()
    assert f"/statistika/teemad/?periood=koik&amp;vastutaja={world.martin.pk}" in body


def test_a_narrowed_period_changes_the_numbers(client, world):
    client.force_login(world.martin)
    everything = client.get("/statistika/teemad/", {"periood": "koik"})
    this_year = client.get("/statistika/teemad/", {"periood": "kaesolev"})
    assert everything.context["cards"][0].value == 12
    assert this_year.context["cards"][0].value == 6


def test_only_the_tabs_that_can_use_a_filter_offer_it(client, world):
    client.force_login(world.martin)
    matters = client.get("/statistika/teemad/")
    historical = client.get("/statistika/ajalooline/")
    assert matters.context["show_track"] is True
    assert matters.context["show_section"] is False
    assert historical.context["show_section"] is True
    assert historical.context["show_track"] is False


def _panel(response) -> str:
    return (
        response.content.decode().split('<details class="filterpanel">')[1].split("</details>")[0]
    )


def test_the_statistika_panel_has_no_record_kind_origin_or_tag(client, world):
    """KO 29.12.2026; the data pages in Haldus keep the first two."""
    client.force_login(world.head)
    panel = _panel(client.get("/statistika/teemad/"))
    for name in ("liik", "paritolu", "silt"):
        assert f'name="{name}"' not in panel
    assert 'name="valdkond"' in panel
    assert '<select class="field__input" name="liik">' in _panel(
        client.get("/statistika/ajalooline/")
    )


def test_an_old_link_keeps_the_filters_the_panel_no_longer_offers(client, world):
    client.force_login(world.head)
    response = client.get("/statistika/teemad/", {"liik": "FULL", "silt": "halduskoormus"})
    panel = _panel(response)
    assert '<input type="hidden" name="liik" value="FULL">' in panel
    assert '<input type="hidden" name="silt" value="halduskoormus">' in panel
    assert "Kirje liik" in [chip.label for chip in response.context["chips"]]


# ---------------------------------------------------------------------------
# Lists
# ---------------------------------------------------------------------------


def test_the_submission_list_is_the_products_only_list_of_them(client, world):
    client.force_login(world.martin)
    response = client.get("/statistika/arvamused/", {"periood": "koik"})
    assert response.status_code == 200
    assert response.context["total"] == 4
    body = response.content.decode()
    assert "Esimene arvamus" in body
    assert "Koostamisel arvamus" not in body  # a draft is not a submission


def test_the_material_list_shows_occurrences_with_their_content_hash(client, world):
    client.force_login(world.martin)
    response = client.get("/statistika/materjalid/", {"periood": "koik"})
    assert response.context["total"] == 9
    body = response.content.decode()
    assert "eelnou.pdf" in body
    assert "eelnou-koopia.pdf" in body  # the same bytes, a second occurrence


def test_an_unknown_materialisation_state_is_a_404_not_an_empty_list(client, world):
    """An empty list would read as "there are none of those"."""
    client.force_login(world.martin)
    assert client.get("/statistika/materjalid/", {"seisund": "kadunud"}).status_code == 404


def test_an_unreadable_uuid_in_a_list_url_is_a_404(client, world):
    client.force_login(world.martin)
    assert client.get("/statistika/arvamused/", {"saaja": "mitte-uuid"}).status_code == 404


def test_the_definitions_page_lists_the_whole_catalogue(client, world):
    from app.reporting.metric_catalogue import CATALOGUE

    client.force_login(world.martin)
    response = client.get("/statistika/definitsioonid/")
    assert response.status_code == 200
    assert len(response.context["definitions"]) == len(CATALOGUE)
    body = response.content.decode()
    assert "Teemasid perioodil" in body
    assert "MATTERS_TOTAL@1" in body


def test_the_definitions_page_names_what_is_never_measured(client, world):
    client.force_login(world.martin)
    body = client.get("/statistika/definitsioonid/").content.decode()
    assert "tootlikkus" in body.lower()
    assert "18.8" in body


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def test_the_matter_export_carries_provenance_columns(client, world):
    client.force_login(world.martin)
    body = csv_body(client.get("/statistika/eksport/teemad.csv", {"periood": "koik"}))
    header = body.splitlines()[0]
    assert header.split(";")[:5] == [
        "viide",
        "pealkiri",
        "kirje_liik",
        "paritolu",
        "aruandlusaasta",
    ]
    assert len(body.strip().splitlines()) == 13  # header plus eleven visible Matters


def test_the_export_opens_in_a_spreadsheet_here(client, world):
    """Semicolons and a byte-order mark, or it lands in one column of mojibake."""
    client.force_login(world.martin)
    response = client.get("/statistika/eksport/teemad.csv", {"periood": "koik"})
    raw = b"".join(response.streaming_content)
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b";" in raw
    assert "Näidisteema" in raw.decode("utf-8-sig") or "eelnõu" in raw.decode("utf-8-sig")


def test_the_export_respects_the_active_filters(client, world):
    client.force_login(world.martin)
    everything = csv_body(client.get("/statistika/eksport/teemad.csv", {"periood": "koik"}))
    narrowed = csv_body(client.get("/statistika/eksport/teemad.csv", {"periood": "kaesolev"}))
    assert len(everything.strip().splitlines()) == 13
    assert len(narrowed.strip().splitlines()) == 7


def test_the_submission_export_keeps_addressees_and_copies_apart(client, world):
    client.force_login(world.martin)
    body = csv_body(client.get("/statistika/eksport/arvamused.csv", {"periood": "koik"}))
    header, *rows = body.strip().splitlines()
    assert "adressaadid" in header and "teadmiseks" in header
    first = next(row for row in rows if "Esimene arvamus" in row)
    columns = first.split(";")
    assert "Näidisministeerium" in columns[5]
    assert "Näidiskomisjon" in columns[6]


def test_the_material_export_shows_the_duplicate_as_two_rows(client, world):
    client.force_login(world.martin)
    body = csv_body(client.get("/statistika/eksport/materjalid.csv", {"periood": "koik"}))
    rows = body.strip().splitlines()[1:]
    assert len(rows) == 9
    hashes = [row.split(";")[5] for row in rows]
    assert len(set(hashes)) == 8  # one SHA-256 appears twice, on purpose


def test_the_quality_export_marks_which_rows_are_limitations(client, world):
    client.force_login(world.martin)
    body = csv_body(client.get("/statistika/eksport/andmekvaliteet.csv"))
    header, *rows = body.strip().splitlines()
    assert header.split(";") == ["jarjekord", "arv", "on_katvuse_markus", "selgitus"]
    assert any(row.split(";")[2] == "jah" for row in rows)
    assert any(row.split(";")[2] == "ei" for row in rows)


def test_an_unknown_export_is_a_404(client, world):
    client.force_login(world.martin)
    assert client.get("/statistika/eksport/koik.csv").status_code == 404


# ---------------------------------------------------------------------------
# Data quality
# ---------------------------------------------------------------------------


def test_the_quality_page_separates_tasks_from_limitations(client, world):
    client.force_login(world.martin)
    response = client.get("/statistika/andmekvaliteet/")
    queues = response.context["queues"]
    by_key = {queue.key: queue for queue in queues}

    assert by_key["reconciliation_conflict"].count == 1
    assert by_key["reconciliation_conflict"].is_coverage_note is False
    assert by_key["reading_order"].is_coverage_note is True
    assert by_key["materialisation_empty"].is_coverage_note is True


def test_the_attention_total_excludes_coverage_limitations(client, world, reporting_context):
    from app.reporting import metric_catalogue as keys
    from app.reporting.selectors.quality import queues
    from app.reporting.services import compute

    context = reporting_context(world.martin)
    actionable = [queue for queue in queues(context) if not queue.is_coverage_note]
    assert compute(keys.DATA_QUALITY_ATTENTION, context).value == sum(
        queue.count for queue in actionable
    )


def test_an_archive_matter_without_a_next_action_is_never_a_queue_row(
    client, world, reporting_context
):
    """Five archive rows have none, and not one of them is a defect."""
    from app.reporting.selectors.quality import queues

    row = next(
        queue
        for queue in queues(reporting_context(world.martin))
        if queue.key == "active_without_next_action"
    )
    assert row.count == 1


def test_the_quality_page_says_what_it_deliberately_does_not_measure(client, world):
    client.force_login(world.martin)
    body = client.get("/statistika/andmekvaliteet/").content.decode()
    assert "LEGACY_MEMBER_ASKED_COUNT" in body
    assert "vastamismäära" in body


def test_a_reader_who_cannot_open_the_review_queue_is_told_where_it_lives(world, reporting_context):
    """A number with no link and no explanation reads as a dead end.

    The queue can create Matters, so it stays administrator-only. What a lawyer
    gets instead is the count and a sentence saying whose job it is.

    Since docs/adr/0181 an administrator without a business role reads no
    business content, so counts no conflict and is shown no row; the
    administrator who sees the linked row holds a break-glass grant.
    """
    from datetime import timedelta

    from app.accounts.services import grant_break_glass
    from app.reporting.selectors.quality import queues

    def conflict_rows(viewer):
        return [
            queue
            for queue in queues(reporting_context(viewer))
            if queue.key == "reconciliation_conflict"
        ]

    assert conflict_rows(world.admin) == []
    grant_break_glass(
        user=world.admin,
        granted_by=world.head,
        reason="Ajaloo sidumise ülevaatus",
        duration=timedelta(hours=1),
    )

    for viewer, expect_link in ((world.martin, False), (world.admin, True)):
        row = next(
            queue
            for queue in queues(reporting_context(viewer))
            if queue.key == "reconciliation_conflict"
        )
        assert bool(row.url) is expect_link
        assert ("halduri ajaloo-ülevaatuse" in row.explanation) is not expect_link


# --------------------------------------------------------------------------
# Every year, directly selectable.
#
# The quick choices answer "how are we doing now". A twenty-year register is
# mostly consulted one year at a time, and until now the only way to reach 2014
# was to click a chart bar and read the URL (Stage-2E.1 brief 9, 10).
# --------------------------------------------------------------------------


def _year_labels(response):
    """«Vali aasta» in the shared filter bar (KO 18.12.2026)."""
    return [year.label for year in response.context["period_bar"].years]


def test_every_register_year_is_offered_newest_first(client, world, reporting_context):
    from django.urls import reverse

    client.force_login(world.martin)
    response = client.get(reverse("reporting:matters"))

    years = _year_labels(response)
    assert years, "no year picker was rendered"
    assert years == sorted(years, reverse=True)


@pytest.mark.parametrize("year", ["2011", "2018", "2024", "2025", "2026"])
def test_a_single_year_can_be_selected_by_url(client, world, year):
    from django.urls import reverse

    client.force_login(world.martin)
    response = client.get(reverse("reporting:matters"), {"periood": year})

    assert response.status_code == 200
    assert response.context["reporting"].period.key == year
    assert response.context["reporting"].period.start_year == int(year)
    assert response.context["reporting"].period.end_year == int(year)


def test_all_years_remains_a_choice_beside_the_individual_ones(client, world):
    """The quick choices are not replaced by the year list, only joined by it.

    "How are we doing now" and "what happened in 2014" are different questions,
    and a page that could only answer the second would be a worse page
    (Stage-2E.1 brief 9).
    """
    from django.urls import reverse

    client.force_login(world.martin)
    response = client.get(reverse("reporting:matters"), {"periood": "koik"})

    period = response.context["reporting"].period
    assert period.is_all
    assert period.start_year is None and period.end_year is None

    quick = {choice.label for choice in response.context["period_bar"].quick}
    assert {"Käesolev aasta", "Viimased 5 aastat", "Kõik aastad"} <= quick


def test_a_selected_year_is_the_one_marked_selected(client, world):
    """Exactly one, and the right one. Nothing marked is worse than nothing
    offered: the reader is then guessing what they are looking at."""
    from django.urls import reverse

    client.force_login(world.martin)
    years = _year_labels(client.get(reverse("reporting:matters")))
    if not years:
        pytest.skip("this world has no register years")

    bar = client.get(reverse("reporting:matters"), {"periood": years[0]}).context["period_bar"]
    assert [year.label for year in bar.years if year.active] == [years[0]]
    assert bar.year_choice.label == years[0]
    assert not any(choice.active for choice in bar.quick)


def test_the_year_filter_applies_on_every_tab(client, world):
    from django.urls import reverse

    client.force_login(world.martin)
    for name in ("matters", "activity", "historical", "quality"):
        response = client.get(reverse(f"reporting:{name}"), {"periood": "2024"})
        assert response.status_code == 200, name
        assert response.context["reporting"].period.key == "2024", name


def test_a_onenote_only_matter_never_contributes_a_selectable_year(client, world):
    """Its `reporting_year` is when somebody last edited the page.

    Offering that as a year would invite a reader to filter on one nobody filed
    anything under (app/matters/enums.py).
    """
    from django.urls import reverse

    from app.matters.enums import MatterOrigin
    from tests import factories

    # No register reference at all, which is what a OneNote-only Matter is:
    # the year and the number are null together, as the constraint requires.
    factories.MatterFactory(
        origin=MatterOrigin.LEGACY_ONENOTE,
        reporting_year=1999,
        reference_year=None,
        reference_number=None,
    )
    client.force_login(world.martin)

    assert "1999" not in _year_labels(client.get(reverse("reporting:matters")))


def test_a_year_that_exists_only_in_restricted_records_is_not_offered(client, world):
    """An empty year in a list is itself a disclosure."""
    from django.urls import reverse

    from app.core.enums import Visibility
    from app.matters.enums import MatterOrigin
    from tests import factories

    factories.MatterFactory(
        origin=MatterOrigin.LEGACY_IMPORT,
        reporting_year=1998,
        reference_year=1998,
        visibility=Visibility.RESTRICTED,
        owner=factories.UserFactory(),
    )
    # A lawyer may see the restricted record since docs/adr/0042, and a READER
    # since docs/adr/0181, so the year it alone occupies is legitimately offered
    # to both. Asked as an administrator without a business role, for whom the
    # year would still be a disclosure of a record they cannot open.
    client.force_login(world.reader)
    assert "1998" in _year_labels(client.get(reverse("reporting:matters")))

    client.force_login(world.admin)
    assert "1998" not in _year_labels(client.get(reverse("reporting:matters")))


@pytest.mark.parametrize("tab", ["historical", "quality", "definitions"])
def test_the_haldus_pages_offer_no_period(client, world, tab):
    """None of their figures follow one; Definitsioonid has nothing to narrow at all
    (KO 31.12.2026)."""
    from django.urls import reverse

    client.force_login(world.martin)
    page = client.get(reverse(f"reporting:{tab}"), {"periood": "kaesolev"}).content.decode()
    assert 'aria-label="Periood"' not in page and "Vali aasta" not in page
    narrows = tab != "definitions"
    assert ("+ Filter" in page) is narrows and ("Kõik juristid" in page) is narrows

"""Where the closed Teemad made from OneNote pages are (docs/adr/0285): in the Teemad
table and search like any finished Teema, in no figure, suggestion or nightly job.
Every name is invented."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.legacy_import import onenote_archive_teemad as archive
from app.matters.enums import ONENOTE_ARCHIVE_IMPORT, MatterOrigin, RecordMode
from app.matters.models import Matter
from tests import factories

pytestmark = pytest.mark.django_db

TITLE = "Kuukivimi leht"
#: What no page says about one of these (docs/adr/0285 §8).
MARKS = (
    "Arhiveeritud",
    "Arhiivikirje",
    "Imporditud OneNote'ist",
    "Kirje liik",
    "Päritolu",
    "pole allikas kirjas",
    "badge--archive",
)


def make(*titles: str) -> list[Matter]:
    """The import's own writing step: what the command leaves, without its gates."""
    rows = tuple(
        archive.ListedTeema(title, (f"{n:08X}-AAAA-4BBB-8CCC-0123456789AB",), 2017)
        for n, title in enumerate(titles, 1)
    )
    listed = archive.ArchiveList(rows, "a" * 64)
    made = [archive._write(listed, one, {}, "b" * 64, "") for one in rows]
    return list(Matter.objects.filter(pk__in=made))


def reopened(matter: Matter) -> Matter:
    """«Ava uuesti», pressed by a person."""
    from app.matters.closure_services import reopen_matter_into_stage

    actor = factories.UserFactory()
    reopen_matter_into_stage(matter=matter, stage=factories.StageFactory(), actor=actor)
    return Matter.objects.get(pk=matter.pk)


@pytest.fixture
def ours(db) -> Matter:
    return make(TITLE)[0]


@pytest.fixture
def older(db) -> Matter:
    """An older OneNote-only Teema: the same origin, no record of this import."""
    return factories.ArchiveMatterFactory(
        title="Vanem märkmikuteema", origin=MatterOrigin.LEGACY_ONENOTE, is_open=False
    )


# -- the mark --------------------------------------------------------------------------


def test_only_the_imports_own_record_marks_them(ours, older):
    assert ours.is_onenote_archive and not older.is_onenote_archive
    assert list(Matter.objects.onenote_archive()) == [ours]
    assert list(Matter.objects.without_onenote_archive()) == [older]
    # Another importer's record on an older one is no mark either.
    from app.legacy_import.models import EvidencePilotRecord

    EvidencePilotRecord.objects.create(
        pilot="muu-piloot",
        pilot_version="1",
        package_sha256="c" * 64,
        record_key="x",
        record_kind="MATTER",
        matter=older,
    )
    assert list(Matter.objects.onenote_archive()) == [ours]
    assert ONENOTE_ARCHIVE_IMPORT == "onenote-archive"


# -- the register ----------------------------------------------------------------------


def _rows(client: Any, query: str) -> str:
    response = client.get(reverse("matters:matter_list") + query)
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.parametrize(
    ("query", "shown"),
    [
        ("", False),  # closed, so not among the open ones
        ("?olek=suletud", True),
        ("?olek=koik", True),
        ("?olek=koik&aasta=teadmata", True),
        ("?olek=koik&q=Kuukivimi", True),
        ("?olek=koik&paritolu=LEGACY_ONENOTE", True),
        ("?olek=koik&paritolu=LEGACY_IMPORT", False),
        # What a figure of Statistika opens: no figure counts them.
        ("?olek=koik&andmed=paris", False),
        ("?olek=koik&paritolu=LEGACY_ONENOTE&andmed=paris", False),
    ],
)
def test_the_teemad_table_has_them_like_any_other_finished_teema(
    ours, older, client, specialist, query, shown
):
    client.force_login(specialist)
    page = _rows(client, query)
    assert (TITLE in page) is shown
    if "suletud" in query or "ONENOTE" in query:
        assert older.title in page


@pytest.mark.parametrize("extra", [{}, {"q": "Kuukivimi"}, {"andmed": "paris"}])
def test_the_number_on_each_tab_is_the_number_of_rows(ours, older, specialist, extra):
    from django.http import QueryDict

    from app.matters.register_selection import register_rows
    from app.matters.register_views import _segment_counts

    factories.MatterFactory()
    for status in ("avatud", "suletud", "koik"):
        params = QueryDict(mutable=True)
        params.update({**extra, "olek": status})
        rows = register_rows(specialist, params).values("pk").distinct().count()
        assert _segment_counts(specialist, params)[status] == rows, status
    assert _segment_counts(specialist)["suletud"] == 2


def test_both_excel_files_have_them_and_call_them_nothing_else(ours, older, specialist):
    from io import BytesIO

    from openpyxl import load_workbook

    from app.matters.register_export import full_population, full_workbook
    from app.reporting.legacy_workbook import legacy_population

    assert set(full_population(specialist)) == {ours, older}
    assert list(legacy_population(specialist)) == [older]  # a figure's workbook
    book, total = full_workbook(specialist)
    book.save(saved := BytesIO())
    row = next(
        [str(cell) for cell in line if cell not in (None, "")]
        for sheet in load_workbook(saved).worksheets
        for line in sheet.iter_rows(values_only=True)
        if TITLE in line
    )
    assert total == 2
    assert not any("rhiiv" in cell or "OneNote" in cell for cell in row), row


def test_a_table_of_them_costs_no_query_a_row(ours, older, django_assert_num_queries):
    from app.matters.models import tell_onenote_pages

    rows = list(Matter.objects.filter(pk__in=[ours.pk, older.pk]))
    with django_assert_num_queries(1):
        tell_onenote_pages(rows)
        assert {m.pk: m.shows_archive_mark for m in rows} == {ours.pk: False, older.pk: True}


# -- search and the page ---------------------------------------------------------------


def test_search_and_the_address_find_them(ours, client, specialist):
    from app.search.services import search_matters

    assert [r.matter.pk for r in search_matters(query="Kuukivimi", user=specialist)] == [ours.pk]
    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", args=[ours.pk]))
    assert page.status_code == 200
    found = client.get(reverse("search:search"), {"q": "Kuukivimi"}).content.decode()
    assert TITLE in found and "Lõpetatud" in found and "badge--archive" not in found


def _said_about(client: Any, matter: Matter) -> str:
    """Everything the Teema's pages say, its history and its edit page included."""
    names = ("matter_detail", "matter_documents", "matter_changes", "matter_edit")
    pages = [client.get(reverse(f"matters:{name}", args=[matter.pk])) for name in names]
    assert {page.status_code for page in pages} == {200}
    return " ".join(page.content.decode().replace("&#x27;", "'") for page in pages)


def test_to_a_reader_it_is_a_finished_teema_and_nothing_more(ours, older, client, specialist):
    """Owner, 2.1.2027: «It is a topic. If it's finished, it says it's finished.»"""
    client.force_login(specialist)
    assert ours.work_status.label == "Lõpetatud"
    said = _said_about(client, ours)
    assert "Lõpetatud" in said and "Teema on suletud." in said
    for word in MARKS:
        assert word not in said, word
    # An older OneNote-only record is not ours to reword.
    assert older.shows_register_archive_notice and older.shows_archive_mark
    assert older.work_status.label == "Mitteaktiivne"
    assert "Arhiivikirje." in _said_about(client, older)


def test_the_search_filters_do_not_hide_them(ours, client, specialist):
    client.force_login(specialist)
    page = client.get(reverse("search:search"), {"q": "Kuukivimi", "olek": "suletud"})
    assert page.status_code == 200
    assert TITLE in page.content.decode().replace("<mark>", "").replace("</mark>", "")


# -- Statistika ------------------------------------------------------------------------


def test_the_report_populations_leave_them_out(ours, older, specialist):
    from app.reporting.opinions import matter_facts
    from app.reporting.report_builder.sources import readable_matters

    assert list(readable_matters(specialist)) == [older]
    assert set(matter_facts(specialist)) == {older.pk}


# -- ChatGPT's readers -----------------------------------------------------------------


def test_the_mcp_list_leaves_them_out_and_search_keeps_them(ours, older, specialist, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    from app.mcp_server import query_data, readers

    rows = readers.list_matters(specialist, is_open=None, record_mode="ARCHIVE")
    assert rows["total"] == 1
    assert list(query_data._matters(specialist, False)) == [older]
    assert TITLE in str(readers.search_results(specialist, "Kuukivimi"))


# -- suggestions, news, reminders, AI helpers ------------------------------------------


@pytest.fixture
def with_file(ours, capture_evidence, pdf_bytes) -> Matter:
    capture_evidence(ours, pdf_bytes, "kuukivimi-arvamus.pdf", "application/pdf")
    return ours


def test_a_files_details_do_not_say_where_it_was_taken_from(with_file, client, specialist):
    """The note is kept in the data, for tracing a file back (owner, 2.1.2027)."""
    from app.documents.models import Document

    Document.objects.filter(matter=with_file).update(provenance_note="OneNote: Maksud → Kuukivimi")
    client.force_login(specialist)
    document = Document.objects.get(matter=with_file)
    panel = client.get(reverse("documents:document_panel", args=[document.pk])).content.decode()
    assert "SHA-256" in panel
    assert "Päritolu" not in panel and "Maksud → Kuukivimi" not in panel


def test_news_and_overviews_never_reach_them(with_file):
    from app.ai_helpers.news_watch import documents_since
    from app.ai_helpers.overview_watch import teemad_since

    day = timezone.localdate() - dt.timedelta(days=30)
    named = {matter for hits in documents_since(day).values() for matter, _ in hits}
    assert with_file.pk not in named
    assert with_file not in teemad_since(day)


def test_no_public_fact_of_theirs_is_sent_to_a_model(ours, older):
    from app.register_watch import outbound

    assert not outbound.may_send(ours) and outbound.may_send(older)
    assert list(outbound.sendable_matters()) == [older]


def test_they_are_never_suggested_as_a_similar_teema(specialist):
    from app.related_materials.engine import suggestions_for

    title = "Pakendiseaduse muutmise seaduse eelnõu pakendiaruandlus"
    asking = factories.MatterFactory(title=title)
    control = factories.ArchiveMatterFactory(title=title, is_open=False)
    ours = make(title)[0]
    found = {s.matter.pk for s in suggestions_for(asking, specialist).matters}
    assert control.pk in found
    assert ours.pk not in found


def test_an_opinion_on_one_is_on_no_opinion_list(ours, older, specialist):
    from app.mcp_server import query_data
    from app.submissions import workspace

    factories.SubmissionFactory(matter=ours)
    kept = factories.SubmissionFactory(matter=older)
    assert list(workspace.listed(specialist)) == [kept]
    assert ours.pk not in set(
        query_data._opinions(specialist, False).values_list("matter_id", flat=True)
    )


def test_changes_on_one_are_no_activity(ours, specialist):
    from app.matters import overview
    from app.matters.matter_edit_services import set_matter_title

    other = factories.MatterFactory()
    for matter in (ours, other):
        set_matter_title(matter=matter, value=f"{matter.title} uus", actor=specialist)
    since = timezone.localdate() - dt.timedelta(days=7)
    named = {e.matter_id for e in overview._authorized_change_events(specialist, since)}
    assert named == {other.pk}


@pytest.mark.parametrize("name", ["matters:department", "matters:my_work", "matters:inbox"])
def test_the_everyday_pages_do_not_name_them(ours, client, specialist, name):
    client.force_login(specialist)
    page = client.get(reverse(name), follow=True)
    assert page.status_code == 200
    assert TITLE not in page.content.decode()


# -- bulk operations -------------------------------------------------------------------


def test_the_bulk_hand_over_passes_them_by(ours, older, specialist, rf):
    from app.matters.handover_views import _selection

    request = rf.post("/", {"teemad": [str(ours.pk), str(older.pk)]})
    request.user = specialist
    assert _selection(request, "") == ([older], 1)


def test_the_policy_area_import_passes_them_by(ours):
    from app.legacy_import.onenote_policy_areas import build_policy_area_plan
    from app.legacy_import.source_pages import MatterSourcePage
    from tests.test_onenote_archive_teemad import page_row

    MatterSourcePage.objects.create(
        matter=ours, source_page=page_row(1), match_method="ONENOTE_ONLY_MATTER"
    )
    assert str(ours.pk) not in str(build_policy_area_plan())


def test_they_are_closed_archive_rows_for_every_rule_on_open_work(ours):
    assert (ours.is_open, ours.record_mode) == (False, RecordMode.ARCHIVE)


# -- reopened by a person --------------------------------------------------------------


def _on_the_lists(client: Any) -> dict[str, bool]:
    pages = {name: reverse(f"matters:{name}") for name in ("my_work", "matter_list", "department")}
    pages["closed"] = f"{pages['matter_list']}?olek=suletud"
    return {name: TITLE in client.get(url).content.decode() for name, url in pages.items()}


def test_a_reopened_one_is_an_ordinary_teema_for_good(ours, client, specialist, settings):
    """On every list while open, still counted when closed again, never the register's."""
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    from app.matters.closure_services import close_matter, reopen_matter_into_stage
    from app.matters.register_export import full_population
    from app.mcp_server import readers
    from app.workflow.enums import Disposition

    client.force_login(specialist)
    page = reverse("matters:matter_detail", args=[ours.pk])
    assert {name for name, there in _on_the_lists(client).items() if there} == {"closed"}

    Matter.objects.filter(pk=ours.pk).update(owner=specialist)
    ours.refresh_from_db()
    reopen_matter_into_stage(matter=ours, stage=factories.StageFactory(), actor=specialist)
    ours = Matter.objects.get(pk=ours.pk)
    assert (ours.is_open, ours.record_mode, ours.origin) == (
        True,
        RecordMode.FULL,
        MatterOrigin.LEGACY_ONENOTE,
    )
    assert _on_the_lists(client) == {
        "my_work": True,
        "matter_list": True,
        "department": True,
        "closed": False,
    }
    assert ours in full_population(specialist)
    assert readers.list_matters(specialist, is_open=True, record_mode="FULL")["total"] == 1
    body = client.get(page).content.decode()
    assert "Arhiveeritud" not in body and "Arhiivikirje" not in body

    close_matter(matter=ours, disposition=Disposition.COMPLETED, actor=specialist)
    assert Matter.objects.without_onenote_archive().filter(pk=ours.pk).exists()
    assert _on_the_lists(client)["closed"]
    # The mark alone, for the Lovable replacement, its inventory and the undo.
    assert list(Matter.objects.made_from_onenote_page()) == [ours]

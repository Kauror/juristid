"""«Muud tööd» (docs/adr/0290): a page for work that is no Teema, kept year by year.

Every name here is invented.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.errors import DomainError
from app.documents.models import Document
from app.matters.models import Matter
from app.other_work import services
from app.other_work.models import OtherWorkFile, OtherWorkRow, OtherWorkYear
from tests import factories

pytestmark = pytest.mark.django_db

TITLE = "Kuukivimi küsitlused"
WORDS = "Saatsime ebemeloenduri vastused"
FILE = "ebemeloendur.pdf"
YEAR = "2026"


def upload(content: bytes, name: str = FILE) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type="application/pdf")


def make_page(
    actor: Any, pdf: bytes | None = None, *, title: str = TITLE, ended: bool = False
) -> Matter:
    """A page with one year, and in it one row with words and, given ``pdf``, a file."""
    work = services.create_work(title=title, owner=actor, actor=actor, year=YEAR)
    services.add_row(
        work=work,
        year=work.other_work_years.get(),
        happened_on=dt.date(2026, 11, 3),
        text=WORDS,
        uploads=[upload(pdf)] if pdf else [],
        actor=actor,
    )
    if ended:
        services.end_work(work=work, actor=actor)
    return Matter.with_other_work.get(pk=work.pk)


@pytest.fixture
def work(specialist, pdf_bytes) -> Matter:
    return make_page(specialist, pdf_bytes)


@pytest.fixture
def page(work, client, specialist) -> Any:
    """GET or POST one of the page's addresses as its lawyer."""
    client.force_login(specialist)

    def call(name: str = "detail", data: Any = None, query: str = "", **kwargs: Any) -> Any:
        url = reverse(f"other_work:{name}", kwargs={"pk": work.pk, **kwargs})
        return client.get(url + query) if data is None else client.post(url, data)

    return call


def text_of(response: Any) -> str:
    assert response.status_code == 200
    return str(response.content.decode())


# -- the record ------------------------------------------------------------------------


def test_the_everyday_manager_does_not_have_it(work):
    teema = factories.MatterFactory()
    assert list(Matter.objects.all()) == [teema]
    assert set(Matter.with_other_work.all()) == {teema, work}
    assert list(Matter.with_other_work.other_work()) == [work]
    assert work.display_reference == ""


def test_it_can_never_carry_a_number(work):
    with pytest.raises(IntegrityError), transaction.atomic():
        Matter.all_objects.filter(pk=work.pk).update(reference_year=2026, reference_number=7)


def test_one_year_of_a_name(work, specialist):
    with pytest.raises(DomainError, match="juba olemas"):
        services.add_year(work=work, label=f" {YEAR} ", actor=specialist)


# -- where it is not -------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "matters:department",
        "matters:my_work",
        "matters:inbox",
        "matters:matter_list",
    ],
)
def test_the_everyday_pages_do_not_name_it(work, client, specialist, address):
    client.force_login(specialist)
    queries = ("", "?olek=koik", "?olek=suletud") if address.endswith("matter_list") else ("",)
    for query in queries:
        body = text_of(client.get(reverse(address) + query, follow=True))
        assert TITLE not in body
        assert FILE not in body


def test_lists_counts_and_exports_leave_it_out(work, specialist, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    from app.matters import overview
    from app.matters.register_export import full_population
    from app.matters.register_views import _segment_counts
    from app.mcp_server import query_data, readers
    from app.reporting.legacy_workbook import legacy_population
    from app.reporting.opinions import matter_facts
    from app.reporting.report_builder.sources import readable_matters

    teema = factories.MatterFactory()
    assert list(full_population(specialist)) == [teema]
    assert list(legacy_population(specialist)) == [teema]
    assert list(readable_matters(specialist)) == [teema]
    assert set(matter_facts(specialist)) == {teema.pk}
    assert _segment_counts(specialist)["koik"] == 1
    assert list(query_data._matters(specialist, False)) == [teema]
    assert readers.list_matters(specialist, is_open=True)["total"] == 1
    since = timezone.localdate() - dt.timedelta(days=7)
    events = overview._authorized_change_events(specialist, since)
    assert work.pk not in {event.matter_id for event in events}
    assert TITLE not in str(readers.recent_activity(specialist))


def test_no_feed_or_question_of_chatgpt_says_its_files_or_events(
    work, client, department_head, settings
):
    """Read from `ChangeEvent` and `Document`, which know nothing of the kind of page."""
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    from app.mcp_server import query_data, readers

    services.end_work(work=work, actor=department_head)
    for scope in ("mine", "department"):
        told = str(readers.recent_activity(department_head, scope=scope))
        assert TITLE not in told and FILE not in told and str(work.pk) not in told
    for entity in query_data.catalogue():
        answer = query_data.run(department_head, {"entity": entity, "metrics": [{"fn": "count"}]})
        assert all(0 in row.values() for row in answer["rows"]), (entity, answer)
    client.force_login(department_head)
    for address in (
        reverse("matters:department"),
        reverse("matters:my_work"),
        reverse("reporting:quality"),
    ):
        body = text_of(client.get(address, follow=True))
        assert TITLE not in body and FILE not in body


@pytest.mark.parametrize("name", ["add_version", "change_role", "rename", "remove"])
def test_a_teemas_document_doors_do_not_change_its_files(work, client, specialist, name):
    """They start from the file, and know neither its row nor whether the page has ended."""
    client.force_login(specialist)
    document = Document.objects.get(matter=work)
    events = ChangeEvent.objects.count()
    sent = {"title": "Uus nimi", "role": "WORKING_DOCUMENT", "file": upload(b"%PDF-1.4 x")}
    url = reverse(f"documents:{name}", args=[document.pk])
    assert client.post(url, sent).status_code == 404
    assert client.get(reverse("documents:document_panel", args=[document.pk])).status_code == 404
    assert ChangeEvent.objects.count() == events
    document.refresh_from_db()
    assert document.removed_at is None
    # Reading it is another matter.
    version = document.current_version
    assert client.get(reverse("documents:download", args=[version.pk])).status_code == 200


def test_helpers_and_watches_never_reach_it(work):
    from app.ai_helpers.news_watch import documents_since
    from app.ai_helpers.overview_watch import teemad_since
    from app.register_watch import outbound

    day = timezone.localdate() - dt.timedelta(days=30)
    assert work.pk not in {m for hits in documents_since(day).values() for m, _ in hits}
    assert work not in teemad_since(day)
    assert list(outbound.sendable_matters()) == []


def test_it_is_never_suggested_as_a_similar_teema(specialist):
    from app.related_materials.engine import suggestions_for

    title = "Pakendiseaduse muutmise seaduse eelnõu pakendiaruandlus"
    asking = factories.MatterFactory(title=title)
    control = factories.MatterFactory(title=title)
    ours = make_page(specialist, title=title)
    found = {s.matter.pk for s in suggestions_for(asking, specialist).matters}
    assert control.pk in found
    assert ours.pk not in found


def test_the_lovable_inventory_does_not_report_it(work):
    """An unnumbered record Lovable does not have: the nightly check would name it."""
    from app.legacy_import import lovable_inventory

    teema = factories.MatterFactory()
    held = lovable_inventory._read_juristid()
    assert set(held.matters) == {str(teema.pk)}


def test_the_bulk_operations_pass_it_by(work, specialist, rf):
    from app.matters.handover_views import _selection

    teema = factories.MatterFactory(owner=specialist)
    request = rf.post("/", {"teemad": [str(work.pk), str(teema.pk)]})
    request.user = specialist
    assert _selection(request, "") == ([teema], 1)


@pytest.mark.parametrize("name", ["set_action", "close_from_workspace", "matter_edit"])
def test_a_teemas_own_forms_do_not_open_on_it(work, client, specialist, name):
    client.force_login(specialist)
    assert client.get(reverse(f"matters:{name}", args=[work.pk])).status_code in (404, 405)
    assert client.post(reverse(f"matters:{name}", args=[work.pk]), {}).status_code == 404


# -- where it is found -----------------------------------------------------------------


@pytest.mark.parametrize("words", ["Kuukivimi", "ebemeloenduri"])
def test_search_finds_it_by_name_and_by_what_was_done(work, client, specialist, words):
    client.force_login(specialist)
    for query in ({"q": words}, {"q": words, "liik": "teemad"}):
        body = text_of(client.get(reverse("search:search"), query))
        assert str(work.pk) in body
        assert "Muud tööd" in body


def test_search_forgets_a_row_that_was_deleted(work, specialist):
    from app.search.services import search_matters

    def found() -> list[Any]:
        hits = search_matters(query="ebemeloenduri", user=specialist, with_other_work=True)
        return [hit.matter.pk for hit in hits]

    assert found() == [work.pk]
    services.remove_row(row=work.other_work_rows.get(), actor=specialist)
    assert found() == []


def test_a_picker_of_teemad_does_not_offer_it(work, client, specialist):
    from app.search.services import search_matters

    assert search_matters(query="Kuukivimi", user=specialist) == []
    client.force_login(specialist)
    found = client.get(reverse("related_materials:draft_picker"), {"q": "Kuukivimi"})
    assert str(work.pk) not in text_of(found)


def test_a_teema_address_leads_to_the_page(work, client, specialist):
    client.force_login(specialist)
    here = reverse("other_work:detail", args=[work.pk])
    assert client.get(reverse("matters:matter_detail", args=[work.pk]))["Location"] == here
    document = Document.objects.get(matter=work)
    response = client.get(
        reverse("matters:matter_documents", args=[work.pk]), {"dokument": str(document.pk)}
    )
    assert response["Location"].endswith(f"#dokument-{document.pk}")
    assert client.get(reverse("matters:matter_detail", args=[uuid.uuid4()])).status_code == 404


def test_a_teemas_address_is_no_page_here(client, specialist):
    client.force_login(specialist)
    teema = factories.MatterFactory()
    assert client.get(reverse("other_work:detail", args=[teema.pk])).status_code == 404


def test_chatgpt_finds_and_reads_it(work, specialist, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    from app.mcp_server import readers

    assert TITLE in str(readers.search_results(specialist, "Kuukivimi"))
    answer = str(readers.fetch_source(specialist, f"matter:{work.pk}"))
    for said in ("Muud tööd", YEAR, WORDS, FILE):
        assert said in answer


# -- the list --------------------------------------------------------------------------


def test_the_list_says_years_files_and_the_latest_day(work, client, specialist):
    client.force_login(specialist)
    make_page(specialist, title="Teine töö", ended=True)
    body = text_of(client.get(reverse("other_work:list")))
    assert TITLE in body and "3.11.2026" in body
    assert body.count("Lõpetatud") == 1
    assert body.index(TITLE) < body.index("Teine töö")
    searched = text_of(client.get(reverse("other_work:list"), {"otsi": "teine"}))
    assert "Teine töö" in searched and TITLE not in searched


def test_the_teemad_page_has_the_tab(work, client, specialist):
    client.force_login(specialist)
    body = text_of(client.get(reverse("matters:matter_list")))
    assert reverse("other_work:list") in body


def test_a_reader_sees_the_page_and_no_way_to_change_it(work, client, reader):
    client.force_login(reader)
    body = text_of(client.get(reverse("other_work:detail", args=[work.pk])))
    assert WORDS in body
    for control in ("+ Lisa", "+ Uus aasta", "Muuda", "Kustuta", "Lõpeta"):
        assert control not in body


# -- writing ---------------------------------------------------------------------------


def test_a_new_page_with_a_year_and_a_related_teema(client, specialist):
    client.force_login(specialist)
    teema = factories.MatterFactory()
    sent = {
        "title": "Iga-aastane loendus",
        "owner": str(specialist.pk),
        "year": "2027",
        "seo_teemaga_valitud": [str(teema.pk)],
        "salvestus": str(uuid.uuid4()),
    }
    response = client.post(reverse("other_work:create"), sent)
    work = Matter.with_other_work.other_work().get()
    assert response["Location"] == reverse("other_work:detail", args=[work.pk])
    assert [year.label for year in work.other_work_years.all()] == ["2027"]
    # Said on both pages.
    assert teema.title in text_of(client.get(response["Location"]))
    assert work.title in text_of(client.get(reverse("matters:matter_detail", args=[teema.pk])))
    # The same form sent twice makes one page.
    client.post(reverse("other_work:create"), sent)
    assert Matter.with_other_work.other_work().count() == 1


def test_a_page_needs_a_name(client, specialist):
    client.force_login(specialist)
    assert client.post(reverse("other_work:create"), {"title": " "}).status_code == 400
    assert not Matter.with_other_work.exists()


def test_a_new_year_with_its_first_row(work, page, pdf_bytes):
    assert 'value="2027"' in text_of(page(query="?lisa=uus"))
    response = page(
        "row_add",
        {
            "lisa": "uus",
            "new_year": "2027",
            "happened_on": "12.7.2027",
            "text": "Küsimustik tuli",
            "files": [upload(pdf_bytes, "kusimustik.pdf")],
            "url": "https://example.invalid/kysitlus",
            "salvestus": str(uuid.uuid4()),
        },
    )
    assert response.status_code == 302
    row = OtherWorkRow.objects.get(year__label="2027")
    assert (row.happened_on, row.text) == (dt.date(2027, 7, 12), "Küsimustik tuli")
    assert row.files.get().document.title == "kusimustik.pdf"
    body = text_of(page())
    assert body.index("2027") < body.index("Küsimustik tuli") < body.index(WORDS)


def test_a_new_year_may_be_empty_and_a_row_may_not(work, page):
    assert page("row_add", {"lisa": "uus", "new_year": "2027"}).status_code == 302
    assert work.other_work_years.count() == 2
    assert work.other_work_rows.count() == 1
    refused = page("row_add", {"lisa": "koik", "happened_on": "1.1.2027"})
    assert refused.status_code == 400
    assert "Kirjuta, mida tehti" in refused.content.decode()
    taken = page("row_add", {"lisa": "uus", "new_year": "2027", "text": "Kadunud sõnad"})
    assert taken.status_code == 400 and "Kadunud sõnad" in taken.content.decode()


def test_a_refused_file_leaves_nothing_behind(work, page):
    sent = {"lisa": "uus", "new_year": "2028", "text": "x", "files": [upload(b"x", "a.exe")]}
    assert page("row_add", sent).status_code == 400
    assert not OtherWorkYear.objects.filter(label="2028").exists()


def test_a_row_is_corrected_moved_and_its_file_taken_off(work, page, pdf_bytes):
    row = work.other_work_rows.get()
    document = Document.objects.get(matter=work)
    response = page(
        "row_edit",
        {
            "year": "",
            "happened_on": "",
            "text": "Parandatud",
            "url": "",
            "kustuta_fail": [str(document.pk)],
            "files": [upload(pdf_bytes + b"\n", "uus.pdf")],
        },
        row_id=row.pk,
    )
    assert response.status_code == 302
    row.refresh_from_db()
    assert (row.year, row.happened_on, row.text) == (None, None, "Parandatud")
    assert [f.document.title for f in services.live_files(row)] == ["uus.pdf"]
    event = ChangeEvent.objects.get(event_type=ChangeEventType.OTHER_WORK_ROW_CHANGED)
    assert WORDS not in str(event.payload)
    body = text_of(page())
    assert FILE not in body and "uus.pdf" in body


def test_a_deleted_row_takes_its_files_and_an_emptied_year_can_go(work, page):
    year = work.other_work_years.get()
    refused = page("year_remove", {}, year_id=year.pk)
    assert "Aastal on ridu" in refused.content.decode()
    row = work.other_work_rows.get()
    assert page("row_remove", {}, row_id=row.pk).status_code == 302
    assert not Document.objects.filter(matter=work, removed_at__isnull=True).exists()
    assert page("year_remove", {}, year_id=year.pk).status_code == 302
    assert not work.other_work_years.exists()


def test_another_pages_row_and_year_are_not_reached(work, page, specialist):
    other = make_page(specialist, title="Teine töö")
    row, year = other.other_work_rows.get(), other.other_work_years.get()
    assert page("row_remove", {}, row_id=row.pk).status_code == 404
    assert page("row_edit", {"text": "x"}, row_id=row.pk).status_code == 404
    assert page("year_edit", {"label": "x"}, year_id=year.pk).status_code == 404
    assert page("row_add", {"lisa": str(year.pk), "text": "x"}).status_code in (400, 404)
    assert OtherWorkRow.objects.count() == 2


def test_rows_stand_newest_first_and_undated_last(work, specialist):
    from app.other_work.selectors import work_page

    year = work.other_work_years.get()
    for day, text in ((None, "undated"), (dt.date(2026, 12, 1), "december")):
        services.add_row(work=work, year=year, happened_on=day, text=text, actor=specialist)
    shown = work_page(work, specialist)
    assert [line.row.text for line in shown.sections[1].rows] == ["december", WORDS, "undated"]
    assert shown.last == dt.date(2026, 12, 1)
    assert shown.sections[1].span == "3.11–1.12.2026"


def test_the_filename_search_shows_only_its_rows(work, page, specialist):
    services.add_row(work=work, year=None, happened_on=None, text="Muu rida", actor=specialist)
    body = text_of(page(query="?otsi=EBEME"))
    assert FILE in body and "Muu rida" not in body
    assert "Midagi ei leitud." in text_of(page(query="?otsi=puudub"))


# -- ending, and deleting for good -----------------------------------------------------


def test_an_ended_page_is_read_only_until_it_is_reopened(work, page):
    assert page("end", {}).status_code == 302
    body = text_of(page())
    assert "Lõpetatud" in body and "+ Lisa" not in body and "Ava uuesti" in body
    row = work.other_work_rows.get()
    for name, sent, ids in (
        ("row_add", {"lisa": "koik", "text": "x"}, {}),
        ("row_remove", {}, {"row_id": row.pk}),
        ("edit", {"title": "x"}, {}),
    ):
        page(name, sent, **ids)
    work = Matter.with_other_work.get(pk=work.pk)
    assert (work.title, work.other_work_rows.count()) == (TITLE, 1)
    page("reopen", {})
    page("row_add", {"lisa": "koik", "text": "x"})
    assert work.other_work_rows.count() == 2


def test_only_who_may_delete_a_teema_deletes_a_page(work, client, specialist, department_head):
    url = reverse("other_work:delete", args=[work.pk])
    client.force_login(specialist)
    client.post(url, {})
    assert Matter.with_other_work.filter(pk=work.pk).exists()

    client.force_login(department_head)
    asked = text_of(client.get(url))
    assert "jäädavalt" in asked
    fields = dict(re.findall(r'type="hidden" name="(?!csrf)([^"]+)" value="([^"]*)"', asked))
    assert client.post(url, fields)["Location"] == reverse("other_work:list")
    assert not Matter.with_other_work.filter(pk=work.pk).exists()
    for model in (OtherWorkRow, OtherWorkYear, OtherWorkFile):
        assert not model.objects.exists()
    assert not ChangeEvent.objects.filter(matter=work.pk, summary__contains=WORDS).exists()

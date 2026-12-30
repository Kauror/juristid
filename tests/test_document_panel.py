"""The document panel beside Dokumendid (owner, 2026-12-30): `app/documents/panel.py`.

What a file is, its corrections and its evidence detail open over the list
instead of on a page of their own. The browser side is e2e/test_dokumendid_round.py.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.documents.enums import DocumentRole
from app.documents.models import Document
from app.documents.panel import list_path
from app.documents.services import add_evidence_version
from app.search.links import document_path
from tests import factories

pytestmark = pytest.mark.django_db

PDF = "application/pdf"
REMOVE_CLOSED = '<details class="disclosure" id="eemalda-dokument">'


def _file(matter, actor, *, name="kiri.pdf", title="Kiri", body=b"%PDF-1.4 a", document=None):
    document = document or factories.DocumentFactory(matter=matter, title=title)
    add_evidence_version(
        document=document,
        content=body,
        original_filename=name,
        mime_type=PDF,
        uploaded_by=actor,
    )
    return Document.objects.get(pk=document.pk)


@pytest.fixture
def document(evidence_root, normal_matter, specialist):
    return _file(normal_matter, specialist)


def _panel(client, document, part=""):
    url = reverse("documents:document_panel", kwargs={"pk": document.pk})
    return client.get(url, {"paneel": part} if part else {})


def _open(html, block):
    start = html.index(f'id="{block}"')
    return " open" in html[start : html.index(">", start)]


@pytest.mark.parametrize(
    ("part", "edit", "remove", "data"),
    [
        ("muuda", True, False, False),
        ("eemalda", True, True, False),
        ("andmed", False, False, True),
        ("", False, False, True),
        ("<script>", False, False, True),
    ],
)
def test_the_part_that_was_asked_for_stands_open(signed_in, document, part, edit, remove, data):
    html = _panel(signed_in, document, part).content.decode()

    assert _open(html, "muuda-dokumenti") is edit
    assert _open(html, "eemalda-dokument") is remove
    assert _open(html, "dokumendi-andmed") is data
    assert "<script>" not in html


def test_the_panel_holds_the_four_corrections_and_the_evidence(signed_in, document, specialist):
    document = _file(None, specialist, name="parandatud.pdf", body=b"%PDF-1.4 b", document=document)
    response = _panel(signed_in, document)
    html = response.content.decode()

    for route in ("add_version", "rename", "change_role", "remove"):
        assert reverse(f"documents:{route}", kwargs={"pk": document.pk}) in html, route
    assert document.current_version.sha256 in html
    assert "Muutumatu tõend. Baidid ei muutu kunagi — parandus on uus versioon." in html
    for version in document.versions.all():
        assert reverse("documents:open", kwargs={"pk": version.pk}) in html
    assert "<html" not in html
    assert response["Cache-Control"] == "private, no-store"


def test_a_reader_gets_the_details_and_no_correction(client, reader, document):
    client.force_login(reader)
    html = _panel(client, document, "muuda").content.decode()

    assert "Muuda dokumenti" not in html and "<form" not in html
    assert _open(html, "dokumendi-andmed")


def test_a_removed_document_has_no_panel(signed_in, document):
    signed_in.post(reverse("documents:remove", kwargs={"pk": document.pk}))

    assert _panel(signed_in, document).status_code == 404


# -- the list with the panel already open ------------------------------------


def test_the_list_draws_the_drawer_closed_and_empty(signed_in, document):
    html = signed_in.get(list_path(document)).content.decode()

    assert '<div class="mpreview mpreview--document" data-docpanel-drawer hidden>' in html
    assert "data-docpanel-body" not in html


def test_the_address_can_open_the_panel_without_script(signed_in, document):
    html = signed_in.get(list_path(document, part="andmed")).content.decode()

    assert '<div class="mpreview mpreview--document" data-docpanel-drawer>' in html
    assert document.current_version.sha256 in html
    assert f'href="{list_path(document)}" data-docpanel-dismiss' in html


def test_another_teemas_document_opens_nothing_here(signed_in, document, specialist):
    other = factories.MatterFactory(owner=specialist)
    address = reverse("matters:matter_documents", kwargs={"pk": other.pk})
    html = signed_in.get(address, {"dokument": document.pk, "paneel": "andmed"}).content.decode()

    assert document.current_version.sha256 not in html
    assert "data-docpanel-drawer hidden" in html


# -- where a correction returns to -------------------------------------------


def _post(client, route, document, **data):
    return client.post(reverse(f"documents:{route}", kwargs={"pk": document.pk}), data)


@pytest.mark.parametrize(
    ("route", "data"),
    [("rename", {"title": "Uus nimi"}), ("change_role", {"role": DocumentRole.OTHER.value})],
)
def test_a_saved_correction_returns_to_the_list(signed_in, document, route, data):
    response = _post(signed_in, route, document, **data)

    assert response["Location"] == list_path(document)
    html = signed_in.get(response["Location"]).content.decode()
    assert "data-docpanel-drawer hidden" in html
    assert 'class="messages"' in html


@pytest.mark.parametrize(
    ("route", "data", "reason"),
    [
        ("rename", {"title": "   "}, "Kirjuta dokumendi pealkiri."),
        ("add_version", {}, "Vali fail."),
    ],
)
def test_a_refusal_returns_to_the_panel_with_its_reason(signed_in, document, route, data, reason):
    response = _post(signed_in, route, document, **data)

    assert response["Location"] == list_path(document, part="muuda")
    html = signed_in.get(response["Location"]).content.decode()
    panel = html[html.index("data-docpanel-body") :]
    assert reason in panel
    assert _open(panel, "muuda-dokumenti")
    assert REMOVE_CLOSED in panel


# -- the document's own address ------------------------------------------------


def test_the_old_address_leads_to_the_files_row(signed_in, document):
    address = reverse("documents:document_detail", kwargs={"pk": document.pk})

    row = signed_in.get(address)
    assert row.status_code == 302
    assert row["Location"] == document_path(document.matter_id, document.pk)
    assert signed_in.get(address, {"paneel": "andmed"})["Location"] == list_path(
        document, part="andmed"
    )
    # An old refusal's own parameter, and anything made up, is the row.
    for garbled in ({"muuda": "pealkiri"}, {"paneel": "https://example.org/"}):
        assert signed_in.get(address, garbled)["Location"] == row["Location"]


def test_a_sharepoint_reference_has_its_details_too(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    reference = factories.DocumentFactory(
        matter=matter,
        title="Tööfail",
        sharepoint_item_id="naidis-1",
        sharepoint_web_url="https://example.org/toofail",
    )
    address = reverse("matters:matter_documents", kwargs={"pk": matter.pk})
    html = signed_in.get(address).content.decode()
    row = html[html.index(f'id="dokument-{reference.pk}"') :]
    row = row[: row.index("</p>")]

    panel = reverse("documents:document_panel", kwargs={"pk": reference.pk})
    assert f'data-docpanel="{panel}"' in row
    assert "Muuda dokumenti" in _panel(signed_in, reference, "muuda").content.decode()

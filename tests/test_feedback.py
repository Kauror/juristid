"""Tagasiside: comments left on any page, at a spot (docs/adr/0263).

The owner's decisions of 18.12.2026: anybody signed in as a person may leave a
comment; every reader of business content sees all of them, on the page and in
Haldus → Tagasiside, without the administrator sign-in; comments are grouped by
page type, every Teema page in one group; a screenshot is kept with each.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.feedback import pages, services
from app.feedback.models import FeedbackStatus, PageComment
from app.mcp_server import readers
from tests import factories

pytestmark = pytest.mark.django_db

#: The smallest valid PNG: 1×1, transparent.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _save(http: Client, **fields: Any) -> Any:
    body = {
        "path": "/minu-asjad/",
        "page_title": "Minu asjad",
        "selector": "main > h1",
        "element_text": "Minu asjad",
        "body": "Pealkiri on liiga suur.",
        **fields,
    }
    return http.post(
        reverse("feedback:create"), data=json.dumps(body), content_type="application/json"
    )


def _on_page(client: Client, path: str) -> list[dict[str, Any]]:
    response = client.get(reverse("feedback:on_page"), {"path": path})
    assert response.status_code == 200
    return response.json()["comments"]


# -- the page type -----------------------------------------------------------------


def test_every_teema_tab_is_one_family_and_a_statistika_tab_its_own():
    matter = factories.MatterFactory()
    detail = pages.page_for(f"/teemad/{matter.pk}/")
    documents = pages.page_for(f"/teemad/{matter.pk}/dokumendid/?roll=arvamus")
    other = pages.page_for(f"/teemad/{factories.MatterFactory().pk}/")
    assert detail and documents and other
    assert detail.page_family == documents.page_family == other.page_family == pages.TEEMA
    assert detail.page_type == "matters:matter_detail"
    assert documents.page_type == "matters:matter_documents"
    assert detail.matter_id == str(matter.pk)
    stats = pages.page_for("/statistika/teemad/")
    overview = pages.page_for("/statistika/")
    assert stats and overview
    assert stats.page_family != overview.page_family
    assert stats.matter_id is None


@pytest.mark.parametrize(
    "raw",
    [
        "https://evil.example/teemad/",
        "//evil.example/",
        "teemad/",
        "/admin/",
        "/static/x.css",
        "",
        "/ei-ole/",
    ],
)
def test_an_address_that_is_not_a_page_of_juristid_is_refused(raw):
    assert pages.page_for(raw) is None


# -- leaving a comment --------------------------------------------------------------


def test_a_lawyer_leaves_a_comment_with_its_spot_text_and_screenshot():
    lawyer = factories.UserFactory()
    matter = factories.MatterFactory()
    response = _save(
        _client(lawyer),
        path=f"/teemad/{matter.pk}/dokumendid/",
        selector="main .tabs > a:nth-of-type(2)",
        selected_text="Dokumendid",
        selection_before="Teema ",
        selection_after=" (4)",
        offset_x=0.25,
        offset_y=2,
        screenshot=PNG_URL,
        client={"viewport": "1440x900", "theme": "dark", "secret": "dropped"},
    )
    assert response.status_code == 201
    saved = PageComment.objects.get()
    assert saved.author == lawyer
    assert saved.number == 1 and saved.code == "TS-0001"
    assert saved.page_family == pages.TEEMA
    assert saved.page_type == "matters:matter_documents"
    assert saved.matter == matter
    assert saved.selected_text == "Dokumendid"
    assert saved.offset_x == 0.25 and saved.offset_y == 1.0
    assert bytes(saved.screenshot) == PNG
    assert saved.client == {"viewport": "1440x900", "theme": "dark"}
    assert saved.status == FeedbackStatus.OPEN
    assert response.json()["comment"]["has_screenshot"] is True


def test_the_marked_spot_is_kept_and_becomes_an_enlarged_crop():
    from app.feedback import services

    _save(
        _client(factories.UserFactory()),
        screenshot=PNG_URL,
        client={"viewport": "1440x900", "spot": "0.2500,0.5000,0.3000,0.1000"},
    )
    saved = PageComment.objects.get()
    assert saved.client["spot"] == "0.2500,0.5000,0.3000,0.1000"
    style = services.crop_style(saved.client)
    # Box 0.30 wide + 0.04 padding either side = 0.38 of the picture, shown at 100/0.38 %.
    assert "background-size:263.16% " in style
    assert "aspect-ratio:" in style


@pytest.mark.parametrize(
    "client",
    [
        {},
        {"viewport": "1440x900"},
        {"spot": "0.1,0.1,0.2,0.2"},
        {"viewport": "1440x900", "spot": "a,b,c,d"},
        {"viewport": "1440x900", "spot": "0.1,0.1,0,0.2"},
        {"viewport": "0x0", "spot": "0.1,0.1,0.2,0.2"},
        {"viewport": "1440x900", "spot": "nan,0.1,0.2,0.2"},
        "not a dict",
    ],
)
def test_a_missing_or_bad_spot_gives_no_crop(client):
    from app.feedback import services

    assert services.crop_style(client) == ""


def test_numbers_follow_each_other():
    client = _client(factories.UserFactory())
    _save(client)
    _save(client)
    assert sorted(PageComment.objects.values_list("number", flat=True)) == [1, 2]


def test_a_screenshot_that_is_not_a_png_is_dropped_and_the_comment_kept():
    response = _save(
        _client(factories.UserFactory()),
        screenshot="data:image/png;base64," + base64.b64encode(b"<svg/>").decode(),
    )
    assert response.status_code == 201
    assert PageComment.objects.get().screenshot is None


def test_an_empty_comment_or_a_foreign_address_is_refused():
    client = _client(factories.UserFactory())
    assert _save(client, body="   ").json()["error"] == "Kommentaar on tühi."
    refused = _save(client, path="https://evil.example/")
    assert refused.status_code == 400
    assert refused.json()["error"] == "Sellele lehele ei saa tagasisidet jätta."
    assert not PageComment.objects.exists()


def test_nobody_signed_in_leaves_nothing():
    response = _save(Client())
    assert response.status_code in (302, 403)
    assert not PageComment.objects.exists()


def test_the_hourly_limit_stops_a_runaway(monkeypatch):
    monkeypatch.setattr(services, "HOURLY_LIMIT", 2)
    client = _client(factories.UserFactory())
    assert _save(client).status_code == 201
    assert _save(client).status_code == 201
    assert _save(client).json()["error"] == "Liiga palju kommentaare tunni jooksul."


def test_the_button_is_drawn_for_a_signed_in_person():
    page = _client(factories.UserFactory()).get(reverse("matters:my_work"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Anna tagasisidet" in html
    assert 'data-fbk-create="/tagasiside/"' in html


def test_the_button_is_in_the_corner_with_its_words_and_not_on_the_top_bar():
    """The owner, 25.12.2026: as an icon on the bar it was easy to miss (ADR 0263)."""
    page = _client(factories.UserFactory()).get(reverse("matters:my_work"))
    html = page.content.decode()
    assert html.count("data-fbk-toggle") == 1
    bar, rest = html.split("</header>", 1)
    assert "data-fbk-toggle" not in bar
    button = rest.split("data-fbk-toggle", 1)[1].split("</button>", 1)[0]
    assert button.endswith("Anna tagasisidet")


# -- seeing comments -----------------------------------------------------------------


def test_everybody_sees_every_comment_on_the_page_and_the_teema_across_tabs():
    author = factories.UserFactory()
    matter = factories.MatterFactory()
    _save(_client(author), path=f"/teemad/{matter.pk}/")
    other = _client(factories.DepartmentHeadFactory())
    shown = _on_page(other, f"/teemad/{matter.pk}/")
    assert [c["body"] for c in shown] == ["Pealkiri on liiga suur."]
    assert shown[0]["may_change"] is False
    # Only on that address: another Teema's page shows none of it.
    assert _on_page(other, f"/teemad/{factories.MatterFactory().pk}/") == []
    # A reader sees it too.
    assert len(_on_page(_client(factories.ReaderFactory()), f"/teemad/{matter.pk}/")) == 1


def test_a_closed_comment_leaves_the_page_but_stays_in_haldus():
    author = factories.UserFactory()
    client = _client(author)
    _save(client)
    comment = PageComment.objects.get()
    response = client.post(
        reverse("feedback:set_status", args=[comment.pk]),
        {"status": "FIXED", "note": "r165"},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    comment.refresh_from_db()
    assert comment.status == FeedbackStatus.FIXED
    assert comment.resolved_by == author and comment.resolution_note == "r165"
    assert _on_page(client, "/minu-asjad/") == []
    listed = client.get(reverse("haldus:feedback"), {"olek": "closed"})
    assert "Pealkiri on liiga suur." in listed.content.decode()
    # By default the handled comment stays too, as a closed accordion (KO 20.12).
    default = client.get(reverse("haldus:feedback")).content.decode()
    assert "Pealkiri on liiga suur." in default
    assert 'class="fbk-details">' in default and 'class="fbk-details" open' not in default


def test_an_administrator_persona_sees_only_their_own():
    _save(_client(factories.UserFactory()))
    admin = factories.AdministratorFactory()
    assert _on_page(_client(admin), "/minu-asjad/") == []


def test_the_screenshot_is_served_to_those_who_see_the_comment():
    _save(_client(factories.UserFactory()), screenshot=PNG_URL)
    comment = PageComment.objects.get()
    url = reverse("feedback:screenshot", args=[comment.pk])
    shown = _client(factories.ReaderFactory()).get(url)
    assert shown.status_code == 200 and shown["Content-Type"] == "image/png"
    assert shown.content == PNG
    assert _client(factories.AdministratorFactory()).get(url).status_code == 404
    assert Client().get(url).status_code in (302, 404)


# -- changing and deleting ------------------------------------------------------------


def test_only_the_author_deletes_an_open_comment():
    author = factories.UserFactory()
    _save(_client(author))
    comment = PageComment.objects.get()
    url = reverse("feedback:delete", args=[comment.pk])
    assert _client(factories.UserFactory()).post(url).status_code == 404
    assert PageComment.objects.exists()
    assert _client(author).post(url, HTTP_ACCEPT="application/json").status_code == 200
    assert not PageComment.objects.exists()


def test_another_lawyer_cannot_close_a_comment_but_the_head_can():
    _save(_client(factories.UserFactory()))
    comment = PageComment.objects.get()
    url = reverse("feedback:set_status", args=[comment.pk])
    assert _client(factories.UserFactory()).post(url, {"status": "FIXED"}).status_code == 404
    head = _client(factories.DepartmentHeadFactory())
    assert head.post(url, {"status": "WONT_FIX"}).status_code == 302
    comment.refresh_from_db()
    assert comment.status == FeedbackStatus.WONT_FIX


def test_the_author_edits_the_text_while_open():
    author = factories.UserFactory()
    _save(_client(author))
    comment = PageComment.objects.get()
    response = _client(author).post(
        reverse("feedback:edit", args=[comment.pk]),
        {"body": "Uus tekst"},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    comment.refresh_from_db()
    assert comment.body == "Uus tekst"


# -- Haldus → Tagasiside -------------------------------------------------------------------


def test_haldus_groups_ten_teemad_into_one_teema_group_and_shows_the_same_spot():
    client = _client(factories.UserFactory())
    for _ in range(3):
        _save(client, path=f"/teemad/{factories.MatterFactory().pk}/", selector="main .statusline")
    _save(client, path="/statistika/teemad/", page_title="Statistika · Teemad")
    response = client.get(reverse("haldus:feedback"))
    assert response.status_code == 200
    groups = response.context["groups"]
    by_family = {group.family: group for group in groups}
    assert by_family[pages.TEEMA].open_count == 3
    assert by_family[pages.TEEMA].label == "Teema leht"
    assert by_family[pages.TEEMA].shared_spots == [("main .statusline", 3, 3)]
    assert by_family["reporting:matters"].open_count == 1
    html = response.content.decode()
    assert "Teema leht" in html and "Sama koht 3 lehel" in html


def test_haldus_opens_without_the_administrator_sign_in_and_not_for_nobody():
    assert _client(factories.UserFactory()).get(reverse("haldus:feedback")).status_code == 200
    assert Client().get(reverse("haldus:feedback")).status_code in (302, 404)


def test_the_export_is_a_zip_of_json_and_pictures():
    client = _client(factories.UserFactory())
    _save(client, screenshot=PNG_URL)
    response = client.get(reverse("haldus:feedback_export"))
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert sorted(archive.namelist()) == ["TS-0001.png", "tagasiside.json"]
    data = json.loads(archive.read("tagasiside.json"))
    assert data["comments"][0]["screenshot_file"] == "TS-0001.png"


# -- for Claude: commands and MCP readers ---------------------------------------------------


def test_the_export_and_resolve_commands(tmp_path):
    _save(_client(factories.UserFactory()), screenshot=PNG_URL)
    call_command("feedback_export", "--out", str(tmp_path))
    data = json.loads((tmp_path / "tagasiside.json").read_text(encoding="utf-8"))
    assert [c["code"] for c in data["comments"]] == ["TS-0001"]
    assert (tmp_path / "TS-0001.png").read_bytes() == PNG
    call_command("feedback_resolve", "TS-0001", "--note", "r165")
    comment = PageComment.objects.get()
    assert comment.status == FeedbackStatus.FIXED and comment.resolution_note == "r165"


def test_old_screenshots_are_cleared_and_the_text_kept():
    _save(_client(factories.UserFactory()), screenshot=PNG_URL)
    comment = PageComment.objects.get()
    services.set_status(comment, None, FeedbackStatus.FIXED)
    PageComment.objects.update(resolved_at=timezone.now() - timedelta(days=200))
    assert services.clear_old_screenshots() == 1
    comment.refresh_from_db()
    assert comment.screenshot is None and comment.body


def test_the_mcp_readers_list_by_family_and_open_one():
    lawyer = factories.UserFactory()
    client = _client(lawyer)
    _save(client, path=f"/teemad/{factories.MatterFactory().pk}/")
    _save(client, path="/statistika/")
    answer = readers.feedback_list(lawyer)
    assert answer["total"] == 2
    assert {group["page_family"] for group in answer["groups"]} == {
        pages.TEEMA,
        "reporting:dashboard",
    }
    one = readers.feedback_get(lawyer, "TS-0001")
    assert one["code"] == "TS-0001" and one["body"] == "Pealkiri on liiga suur."
    with pytest.raises(readers.NotFound):
        readers.feedback_get(lawyer, "TS-0099")
    with pytest.raises(readers.NotFound):
        readers.feedback_list(factories.AdministratorFactory())

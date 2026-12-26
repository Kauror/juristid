"""Small things a page's own markup has to get right, one test each."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from app.matters.action_forms import CompletePlannedActionForm, FollowUpCheckForm
from app.matters.initiative import set_koda_initiative
from app.register_watch.models import CandidateItem, TopicCandidate, WatchSource
from app.workflow.services import add_planned_action
from tests import factories

pytestmark = pytest.mark.django_db


def _html(client, name: str, data: dict | None = None, **kwargs) -> str:
    response = client.get(reverse(name, kwargs=kwargs or None), data or {})
    assert response.status_code == 200
    return response.content.decode()


def _open_marge(html: str) -> list[str]:
    radios = re.findall(r'<input class="addpick" type="radio" name="marke-liik"[^>]*>', html)
    assert radios
    return [re.search(r'id="([^"]+)"', tag)[1] for tag in radios if "checked" in tag]


@pytest.mark.parametrize(
    ("initiative", "opened"),
    [(False, "marge-arvamuse-tahtaeg-valik"), (True, "marge-tahtaeg-valik")],
)
def test_lisa_opens_on_a_choice_it_offers(signed_in, specialist, initiative, opened):
    matter = factories.MatterFactory(owner=specialist)
    if initiative:
        set_koda_initiative(matter=matter, value=True, actor=specialist)
    assert _open_marge(_html(signed_in, "matters:matter_detail", pk=matter.pk)) == [opened]


def test_the_owner_link_has_its_place_on_the_teema_page(signed_in):
    matter = factories.MatterFactory(owner=None)
    assert _html(signed_in, "matters:matter_detail", pk=matter.pk).count('id="vastutaja"') == 1


def test_a_draft_in_uued_eelnoud_can_be_linked_to(client, department_head):
    client.force_login(department_head)
    draft = TopicCandidate.objects.create(
        title="Pakendiseaduse eelnõu", match_key="pakendiseadus", status="NEW"
    )
    CandidateItem.objects.create(
        candidate=draft,
        source=WatchSource.ADR_MKM,
        external_id="adr:mkm:1",
        title="Pakendiseaduse eelnõu",
        occurred_on=timezone.localdate(),
    )
    assert f'id="kandidaat-{draft.pk}"' in _html(client, "register_watch:candidates")


def test_saabunud_offers_filing_only_to_somebody_who_may_file(client, specialist, reader):
    address = f'href="{reverse("matters:intake")}"'
    client.force_login(reader)
    assert address not in _html(client, "matters:inbox")
    client.force_login(specialist)
    assert address in _html(client, "matters:inbox")


def test_a_search_on_dokumendid_stays_inside_the_role(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    role = "arvamus"
    hidden = '<input type="hidden" name="roll" value="arvamus">'
    assert hidden in _html(signed_in, "matters:matter_documents", {"roll": role}, pk=matter.pk)
    plain = _html(signed_in, "matters:matter_documents", {"otsi": "kiri"}, pk=matter.pk)
    assert 'name="roll"' not in plain


@pytest.mark.parametrize(
    ("template", "form_class"),
    [
        ("matters/partials/planned_done_form.html", CompletePlannedActionForm),
        ("matters/partials/follow_up_check_form.html", FollowUpCheckForm),
    ],
)
def test_a_refused_file_is_told_once(specialist, template, form_class):
    matter = factories.MatterFactory(owner=specialist)
    action = add_planned_action(
        matter=matter,
        text="Kohtu ministeeriumiga",
        target_date=timezone.localdate() + timedelta(days=9),
        actor=specialist,
    )
    refused = SimpleUploadedFile("programm.exe", b"MZ", content_type="application/octet-stream")
    form = form_class({"body": "Tehtud"}, {"attachments": refused}, action_id=action.pk)
    form.is_valid()
    if not form.errors.get("attachments"):
        form.add_error("attachments", "Faili ei saa lisada.")
    html = render_to_string(template, {"form": form, "matter": matter, "action": action})
    assert html.count(f'id="{form["attachments"].auto_id}_error"') == 1

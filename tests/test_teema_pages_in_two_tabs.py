"""A Teema open in two places: each answer says what happened and keeps the words."""

from __future__ import annotations

import threading
from datetime import UTC, date, datetime

import pytest
from django import forms
from django.db import connection
from django.urls import reverse

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.documents.models import Document
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import close_matter
from app.matters.legal_process import (
    KIND_PHASE,
    legal_process_rail,
    matter_rail,
    phase_context,
)
from app.matters.locks import CLOSED_MATTER_REFUSAL
from app.matters.matter_edit_services import (
    PersonalNoteConflict,
    save_personal_note,
    set_brief_summary,
    set_legal_instruments,
)
from app.matters.matter_page_support import unsaved_content
from app.matters.models import Matter, MatterPersonalNote, MatterProceduralDevelopment
from app.matters.procedural_link_services import (
    PROCEDURAL_LINK_CONFLICT,
    correct_procedural_link,
    record_procedural_link,
)
from app.matters.process_phases import PHASE_EESTI_SEISUKOHT, PHASE_ELI_MENETLUS
from app.matters.website_overview_services import plan_website_overview, publish_website_overview
from app.matters.workspace import add_procedural_development
from app.taxonomy.models import LegalInstrumentType
from app.workflow.enums import Disposition
from tests import factories
from tests.test_edit_two_people import _from_body, _opened

pytestmark = pytest.mark.django_db

LINK = "https://eelnoud.valitsus.ee/main/mount/docList/synthetic-"


@pytest.fixture
def matter(specialist):
    return factories.MatterFactory(owner=specialist, track="")


def _edit(matter) -> str:
    return reverse("matters:matter_edit", kwargs={"pk": matter.pk})


def test_an_owner_who_left_does_not_undo_a_colleagues_hand_over(
    signed_in, matter, specialist, other_specialist
):
    leaver = factories.UserFactory()
    assign_matter(matter=matter, owner=leaver, actor=specialist)
    page = _opened(signed_in, matter)
    assign_matter(matter=Matter.objects.get(pk=matter.pk), owner=other_specialist, actor=specialist)
    leaver.is_active = False
    leaver.save()

    response = signed_in.post(_edit(matter), {**page, "brief_summary": "Parandatud."})

    assert response.status_code == 302
    matter.refresh_from_db()
    assert matter.owner_id == other_specialist.pk
    assert matter.brief_summary == "Parandatud."


def test_a_link_both_changed_is_shown_and_can_then_be_saved(signed_in, matter, specialist):
    link = record_procedural_link(matter=matter, kind="EIS", url=LINK + "1", actor=specialist)
    page = _opened(signed_in, matter)
    correct_procedural_link(
        link=link,
        kind="EIS",
        url=LINK + "2",
        label="",
        actor=specialist,
        expected_revision=link.revision_token,
    )

    page["menetlus-url"] = LINK + "3"
    refused = signed_in.post(_edit(matter), page)
    assert refused.status_code == 409
    body = refused.content.decode()
    # Under the address box, in these words.
    under_the_box = body.split('id="id_menetlus-url_error">', 1)[1].split("</span>", 1)[0]
    assert under_the_box.strip() == (
        "Kolleeg muutis vahepeal menetluse linki. "
        "Mõlemad aadressid on näha; salvestades jääb kehtima sinu oma."
    )
    assert PROCEDURAL_LINK_CONFLICT not in body
    # Both addresses as text on the page, and this person's own still in the box.
    assert f"praegu salvestatud <em>{LINK}2</em>" in body
    assert f"sinu lehel <em>{LINK}3</em>" in body
    assert _from_body(refused, "menetlus-url") == LINK + "3"

    for name in ("menetlus-revision", "base"):
        page[name] = _from_body(refused, name)
    assert signed_in.post(_edit(matter), page).status_code == 302
    link.refresh_from_db()
    assert link.url == LINK + "3"


def test_line_ends_alone_are_no_summary_edit(matter, specialist):
    set_brief_summary(matter=matter, value="Esimene.\nTeine.", actor=specialist)
    events = ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_BRIEF_SUMMARY_SET
    )
    before = events.count()

    set_brief_summary(matter=matter, value="Esimene.\r\nTeine.", actor=specialist)
    assert events.count() == before

    set_brief_summary(matter=matter, value="Esimene.\r\n\r\nTeine.", actor=specialist)
    assert events.count() == before + 1


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_two_first_notes_at_once_are_a_conflict_not_an_error():
    owner = factories.UserFactory()
    matter = factories.MatterFactory(owner=owner)
    together = threading.Barrier(2)
    results: list[object] = []

    def save(body: str) -> None:
        try:
            results.append(
                save_personal_note(matter=matter, author=owner, body=body, expected_revision="")
            )
        except Exception as error:
            results.append(error)
        finally:
            connection.close()

    from app.matters import matter_edit_services

    plain = matter_edit_services.personal_note_revision

    def revision(note):
        if note is None:
            together.wait(timeout=20)
        return plain(note)

    matter_edit_services.personal_note_revision = revision
    try:
        threads = [threading.Thread(target=save, args=(body,)) for body in ("Üks", "Kaks")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    finally:
        matter_edit_services.personal_note_revision = plain

    (saved,) = [item for item in results if isinstance(item, MatterPersonalNote)]
    (refused,) = [item for item in results if not isinstance(item, MatterPersonalNote)]
    assert isinstance(refused, PersonalNoteConflict)
    assert refused.current.body == saved.body


def test_a_plan_a_colleague_published_gives_the_typed_words_back(signed_in, matter, specialist):
    overview = plan_website_overview(matter=matter, actor=specialist)
    publish_website_overview(
        overview=overview,
        url="https://www.koda.ee/et/uudised/kolleegi",
        published_on=date(2026, 9, 1),
        actor=specialist,
    )
    response = signed_in.post(
        reverse(
            "matters:publish_website_overview",
            kwargs={"pk": matter.pk, "overview_id": overview.pk},
        ),
        {
            "title": "Minu pealkiri",
            "url": "https://www.koda.ee/et/uudised/minu",
            "published_on": "02.09.2026",
            "revision": "vana",
        },
    )
    page = response.content.decode()

    assert response.status_code in (400, 409)
    assert 'role="alert"' in page
    assert "Minu pealkiri" in page
    assert "https://www.koda.ee/et/uudised/minu" in page


def test_unsaved_words_leave_out_what_nobody_typed():
    class Form(forms.Form):
        body = forms.CharField(label="Sisu")
        revision = forms.CharField(widget=forms.HiddenInput())

    assert unsaved_content(Form({"body": "Tekst", "revision": "a1b2"})) == [("Sisu", "Tekst")]


def test_a_new_step_comes_back_open_after_a_conflict(signed_in, matter):
    matter.legal_instruments.add(LegalInstrumentType.objects.get(key="seadus"))
    url = reverse("matters:timeline_steps", kwargs={"pk": matter.pk})
    from tests.test_rail_panel_two_editors import _posted

    page = _posted(signed_in.get(url, headers={"HX-Request": "true"}).content.decode())
    signed_in.post(url, {**page, "riigikogu__date": "01.03.2027"})
    refused = signed_in.post(url, {**page, "uus__title": "Komisjoni istung"})

    assert refused.status_code == 409
    assert '<details class="kulgform__new" open>' in refused.content.decode()


def test_dating_a_step_on_a_closed_teema_says_it_is_closed(signed_in, matter, specialist):
    matter.legal_instruments.add(LegalInstrumentType.objects.get(key="seadus"))
    url = reverse("matters:rail_step_date", kwargs={"pk": matter.pk, "key": "riigikogu"})
    assert signed_in.get(url).status_code == 200
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=specialist)

    response = signed_in.post(url, {"precision": "EXACT", "date": "01.03.2027"})

    assert response.status_code == 400
    assert CLOSED_MATTER_REFUSAL in response.content.decode()
    assert signed_in.get(url).status_code == 404


def test_the_ai_tab_asks_a_signed_out_person_to_sign_in(client, matter):
    response = client.get(reverse("matters:matter_ai", kwargs={"pk": matter.pk}))
    assert response.status_code == 302


def test_the_eu_phases_kept_on_a_domestic_file_read_in_their_order(specialist):
    matter = factories.MatterFactory(owner=specialist, track="")
    for phase in (PHASE_ELI_MENETLUS, PHASE_EESTI_SEISUKOHT):
        add_procedural_development(matter=matter, author=specialist, title=phase)
        MatterProceduralDevelopment.objects.filter(matter=matter, title=phase).update(
            process_phase=phase
        )
    set_legal_instruments(
        matter=matter,
        legal_instruments=[LegalInstrumentType.objects.get(key="seadus")],
        actor=specialist,
    )
    context = phase_context(matter=matter)
    rail = legal_process_rail(matter=matter, user=specialist, context=context)
    steps = matter_rail(matter=matter, user=specialist, rail=rail, milestones=[])
    phases = [step.key for step in steps if step.kind == KIND_PHASE]

    assert phases.index(PHASE_ELI_MENETLUS) < phases.index(PHASE_EESTI_SEISUKOHT)


def test_every_year_of_the_teema_stays_on_offer(signed_in, matter):
    for year in (2024, 2025):
        document = factories.DocumentFactory(matter=matter)
        Document.objects.filter(pk=document.pk).update(
            created_at=datetime(year, 5, 4, 12, tzinfo=UTC)
        )
    url = reverse("matters:matter_documents", kwargs={"pk": matter.pk})

    response = signed_in.get(url, {"aasta": "2024"})

    assert response.context["evidence_total"] == 1
    assert response.context["document_years"] == [2025, 2024]

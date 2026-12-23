"""Editable document titles, and `+ Kaasamine` as start then feedback (docs/adr/0142).

DOCUMENTS
* the display title changes through `rename_document`, audited, and nothing
  about the evidence moves — filename, bytes, checksum, MIME type, versions;
* Dokumendid and the document page show the new title, and search finds it.

KAASAMINE
* A — no open round: `+ Kaasamine` opens on `Alusta kaasamist`;
* B — an open round: it opens on `Lisa tagasiside`;
* C — both modes are always drawn and chosen by hand;
* D — the start form asks only start questions and writes the round;
* E — the feedback form asks no start questions, attaches a received-
  feedback record and its files to the round it names;
* F — only completed rounds: back to `Alusta kaasamist`; no round at all: the
  feedback form is still drawn (docs/adr/0170 §2);
* G — a round is never preselected and never required (docs/adr/0170 §3,
  superseding «one open round preselected» and «a round is required»): a
  standalone save is recorded loose and touches no wait;
* H — `Lõpeta kaasamine` is unchanged.
"""

from __future__ import annotations

import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.documents.enums import DocumentRole
from app.documents.links import DocumentLink
from app.documents.models import Document, DocumentVersion
from app.documents.services import (
    DOCUMENT_ALREADY_REMOVED,
    DOCUMENT_TITLE_REQUIRED,
    add_evidence_version,
    remove_document,
    rename_document,
)
from app.matters.closure_services import close_matter
from app.matters.engagement_services import add_engagement, complete_engagement_feedback
from app.matters.enums import EngagementKind, ExternalPositionProvenance
from app.matters.external_position_forms import FEEDBACK_NEEDS_PROVENANCE
from app.matters.locks import CLOSED_MATTER_REFUSAL
from app.matters.models import MatterEngagement, MatterExternalPosition
from app.search.services import result_count
from app.workflow.enums import Disposition
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db


def _document(matter, *, title: str = "skaneeritud_0412_final_v3.pdf") -> Document:
    document = factories.DocumentFactory(
        matter=matter, role=DocumentRole.MEMBER_FEEDBACK, title=title
    )
    add_evidence_version(
        document=document,
        content=b"%PDF-1.4\nsunteetiline sisu",
        original_filename="skaneeritud_0412_final_v3.pdf",
        mime_type="application/pdf",
    )
    document.refresh_from_db()
    return document


def _version_facts(document) -> list[tuple]:
    return list(
        DocumentVersion.objects.filter(document=document)
        .order_by("version_number")
        .values_list("pk", "original_filename", "sha256", "mime_type", "storage_key", "size_bytes")
    )


def _detail(client, matter) -> str:
    return client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()


def _round(matter, actor, title: str) -> MatterEngagement:
    return add_engagement(
        matter=matter,
        kind=EngagementKind.OTHER,
        title=title,
        occurred_on=timezone.localdate(),
        actor=actor,
    )


def _reply_form(body: str) -> str:
    reply = body[body.index('id="kaasamine-tagasiside"') :]
    return reply[: reply.index("</form>")]


def _selected_rounds(reply: str) -> list[str]:
    """The round ids the `Seotud kaasamine` box opens on — never any (§3)."""
    return re.findall(r'<option value="([0-9a-f-]{36})"[^>]*selected', reply)


def _checked(body: str, radio_id: str) -> bool:
    tag = re.search(rf'<input[^>]*id="{radio_id}"[^>]*>', body)
    assert tag, radio_id
    return "checked" in tag.group(0)


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


def test_the_title_changes_and_the_evidence_does_not(normal_matter, specialist):
    document = _document(normal_matter)
    before = _version_facts(document)

    renamed = rename_document(
        document=document, title="  Liidu   vastus eelnõule  ", actor=specialist
    )

    assert renamed.title == "Liidu vastus eelnõule"
    document.refresh_from_db()
    assert document.title == "Liidu vastus eelnõule"
    assert document.current_version.original_filename == "skaneeritud_0412_final_v3.pdf"
    assert _version_facts(document) == before
    assert DocumentVersion.objects.filter(document=document).count() == 1


def test_a_rename_is_audited_with_both_titles(normal_matter, specialist):
    document = _document(normal_matter)

    rename_document(document=document, title="Liidu vastus", actor=specialist)
    rename_document(document=document, title="Liidu vastus", actor=specialist)

    (event,) = ChangeEvent.objects.filter(event_type=ChangeEventType.DOCUMENT_TITLE_CHANGED)
    assert event.object_id == document.pk
    assert event.actor == specialist
    assert event.matter_id == normal_matter.pk
    assert event.payload == {"from": "skaneeritud_0412_final_v3.pdf", "to": "Liidu vastus"}


def test_an_empty_title_and_a_removed_document_are_refused(normal_matter, specialist):
    document = _document(normal_matter)

    with refused(DOCUMENT_TITLE_REQUIRED):
        rename_document(document=document, title="   ", actor=specialist)
    remove_document(document=document, actor=specialist)
    with refused(DOCUMENT_ALREADY_REMOVED):
        rename_document(document=document, title="Uus", actor=specialist)


def test_a_closed_matter_refuses_a_rename(normal_matter, specialist):
    document = _document(normal_matter)
    close_matter(matter=normal_matter, disposition=Disposition.COMPLETED, actor=specialist)

    with refused(CLOSED_MATTER_REFUSAL):
        rename_document(document=document, title="Uus", actor=specialist)
    document.refresh_from_db()
    assert document.title == "skaneeritud_0412_final_v3.pdf"


def test_dokumendid_offers_muuda_and_shows_the_new_title(signed_in, normal_matter):
    document = _document(normal_matter)
    documents_url = reverse("matters:matter_documents", kwargs={"pk": normal_matter.pk})

    before = signed_in.get(documents_url).content.decode()
    assert f'action="{reverse("documents:rename", kwargs={"pk": document.pk})}"' in before
    assert "Muuda" in before

    response = signed_in.post(
        reverse("documents:rename", kwargs={"pk": document.pk}),
        {"title": "Liidu vastus eelnõule", "tagasi": "dokumendid"},
    )

    assert response.status_code == 302
    assert response["Location"] == documents_url
    after = signed_in.get(documents_url).content.decode()
    assert "Liidu vastus eelnõule" in after
    # The filename still reads under the title, as the list already showed it.
    assert "skaneeritud_0412_final_v3.pdf" in after
    detail = signed_in.get(
        reverse("documents:document_detail", kwargs={"pk": document.pk})
    ).content.decode()
    assert "Liidu vastus eelnõule" in detail


def test_search_finds_the_new_title(normal_matter, specialist):
    document = _document(normal_matter, title="Vana pealkiri")

    rename_document(document=document, title="Sünteetiline kõrvalnõude vastus", actor=specialist)

    assert result_count(query="kõrvalnõude", user=specialist) >= 1


# ---------------------------------------------------------------------------
# Kaasamine — the default, and both modes
# ---------------------------------------------------------------------------


def test_a_no_open_round_opens_on_alusta_kaasamist(signed_in, normal_matter):
    body = _detail(signed_in, normal_matter)

    assert _checked(body, "kaasamine-alusta-valik")
    assert not _checked(body, "kaasamine-tagasiside-valik")


def test_b_an_open_round_opens_on_lisa_tagasiside(signed_in, normal_matter, specialist):
    _round(normal_matter, specialist, "Liikmete küsitlus")

    body = _detail(signed_in, normal_matter)

    assert _checked(body, "kaasamine-tagasiside-valik")
    assert not _checked(body, "kaasamine-alusta-valik")


def test_c_both_modes_are_always_offered(signed_in, normal_matter, specialist):
    for _ in range(2):
        body = _detail(signed_in, normal_matter)
        assert 'for="kaasamine-alusta-valik">Alusta kaasamist</label>' in body
        assert 'for="kaasamine-tagasiside-valik">Lisa tagasiside</label>' in body
        assert 'name="kaasamise-liik"' in body
        _round(normal_matter, specialist, "Liikmete küsitlus")


def test_d_the_start_form_asks_only_start_questions_and_writes_the_round(signed_in, normal_matter):
    body = _detail(signed_in, normal_matter)
    begin = body.index('id="kaasamine-alusta"')
    start = body[begin : body.index('id="kaasamine-tagasiside-valik"', begin)]

    for name in (
        "audience",
        "occurred_on",
        "feedback_deadline",
        "smaily_url",
        "alchemer_url",
        "engagement_note",
    ):
        assert f'name="{name}"' in start, name
    # The round's own files are back on the start form (owner's round,
    # 2026-10-07); what came back still is not asked here.
    assert 'name="attachments"' in start
    for name in ("feedback_received", "response_count"):
        assert f'name="{name}"' not in start, name
    assert "Saadud tagasiside" not in start

    response = signed_in.post(
        reverse("matters:add_engagement_compact", kwargs={"pk": normal_matter.pk}),
        {
            "audience": "Liikmed (sünteetiline)",
            "occurred_on": "1.10.2026",
            # Not asked any more; a stale post has nowhere to put them.
            "feedback_received": "Ei tohi salvestuda",
            "response_count": "7",
        },
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    (round_,) = MatterEngagement.objects.filter(matter=normal_matter)
    assert round_.title == "Liikmed (sünteetiline)"
    assert round_.has_open_feedback_wait
    assert round_.feedback_received == ""
    assert round_.response_count is None


def test_e_feedback_attaches_to_the_named_round_with_its_files(
    signed_in, normal_matter, specialist
):
    round_ = _round(normal_matter, specialist, "Liikmete küsitlus")
    body = _detail(signed_in, normal_matter)
    reply = body[body.index('id="kaasamine-tagasiside"') :]
    reply = reply[: reply.index("</form>")]

    # Since docs/adr/0170 the one form for every position: the organisation
    # and how the position reached Koda are asked beside the round.
    for name in ("organisation_name", "provenance", "engagement", "summary", "stated_on"):
        assert f'name="{name}"' in reply, name
    assert 'name="attachments"' in reply
    # No start question, and no `Märkus` since the owner's review of 2026-10-12.
    for name in ("audience", "feedback_deadline", "smaily_url", "lawyer_note"):
        assert f'name="{name}"' not in reply, name
    # One open round, and still not preselected (docs/adr/0170 §3): the person
    # names the round this answers.
    assert f'value="{round_.pk}"' in reply
    assert _selected_rounds(reply) == []

    response = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {
            "engagement": str(round_.pk),
            "summary": "Liikmed toetavad, kaubandus soovib pikemat üleminekut.",
            "stated_on": "3.10.2026",
            # Crafted: the form no longer declares it, so nothing is stored.
            "lawyer_note": "Kokkuvõte telefonist.",
            "attachments": SimpleUploadedFile(
                "vastused.pdf", b"%PDF-1.4\nvastused", content_type="application/pdf"
            ),
        },
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    assert MatterEngagement.objects.filter(matter=normal_matter).count() == 1
    (position,) = MatterExternalPosition.objects.filter(matter=normal_matter)
    assert position.engagement_id == round_.pk
    assert position.provenance == ExternalPositionProvenance.RECEIVED
    assert position.summary.startswith("Liikmed toetavad")
    assert position.lawyer_note == ""
    assert position.stated_on.isoformat() == "2026-10-03"
    link = DocumentLink.objects.get(external_position=position)
    assert link.document.matter_id == normal_matter.pk
    # H, superseded 2026-10-07 (docs/adr/0142 amendment): saving the feedback
    # finishes the round it answers.
    round_.refresh_from_db()
    assert not round_.has_open_feedback_wait
    assert round_.feedback_closed_at is not None


def test_f_only_completed_rounds_opens_on_alusta(signed_in, normal_matter, specialist):
    round_ = _round(normal_matter, specialist, "Möödunud küsitlus")
    complete_engagement_feedback(engagement=round_, actor=specialist)

    body = _detail(signed_in, normal_matter)

    assert _checked(body, "kaasamine-alusta-valik")
    # Since docs/adr/0167 §2 a finished round still takes later answers: the
    # feedback mode offers it, marked — and, since docs/adr/0170 §3, does not
    # preselect it even as the one choice.
    reply = _reply_form(body)
    assert re.search(rf'<option value="{round_.pk}"[^>]*>[^<]*lõpetatud', reply)
    assert _selected_rounds(reply) == []


def test_f_no_round_at_all_still_draws_the_feedback_form(signed_in, normal_matter):
    """Was «Kaasamist ei ole. Alusta kõigepealt kaasamist.» until docs/adr/0170 §2.

    `Lisa tagasiside` records positions that answer no round too, so with no
    round the form is drawn — without a `Seotud kaasamine` box, since there is
    nothing to link — and it saves.
    """
    body = _detail(signed_in, normal_matter)
    reply = _reply_form(body)

    assert "Kaasamist ei ole" not in body
    assert 'name="engagement"' not in reply
    assert 'name="provenance"' in reply and 'name="summary"' in reply

    response = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"provenance": ExternalPositionProvenance.RECEIVED.value, "summary": "Liige helistas."},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    (position,) = MatterExternalPosition.objects.filter(matter=normal_matter)
    assert position.engagement_id is None
    assert not MatterEngagement.objects.filter(matter=normal_matter).exists()


def test_g_one_open_round_is_not_chosen_for_a_standalone_save(signed_in, normal_matter, specialist):
    """The single open round is neither preselected nor guessed (docs/adr/0170 §3).

    Superseded rule: «exactly one open round is preselected». A preselected
    round would turn unsolicited feedback or a published opinion into an answer
    to Koda's consultation and end its wait.
    """
    round_ = _round(normal_matter, specialist, "Liikmete küsitlus")
    assert _selected_rounds(_reply_form(_detail(signed_in, normal_matter))) == []

    response = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"provenance": ExternalPositionProvenance.RECEIVED.value, "summary": "Omal algatusel."},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    (position,) = MatterExternalPosition.objects.filter(matter=normal_matter)
    assert position.engagement_id is None
    round_.refresh_from_db()
    assert round_.has_open_feedback_wait
    assert round_.feedback_closed_at is None


def test_g_several_open_rounds_need_no_choice_and_keep_waiting(
    signed_in, normal_matter, specialist
):
    """Superseded rule: «several open rounds — a round is required».

    The round is optional now (docs/adr/0170 §3). What is still required is the
    provenance, which is stated and never inferred (docs/adr/0091 §3.2): a save
    that states neither round nor provenance is refused, writes nothing and
    reopens `Lisa tagasiside`. Stated, it saves loose, and both waits stay open.
    """
    first = _round(normal_matter, specialist, "Esimene küsitlus")
    second = _round(normal_matter, specialist, "Teine küsitlus")

    reply = _reply_form(_detail(signed_in, normal_matter))
    assert f'value="{first.pk}"' in reply and f'value="{second.pk}"' in reply
    assert _selected_rounds(reply) == []

    refusal = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"summary": "Kelle kohta?"},
        headers={"HX-Request": "true"},
    )

    assert refusal.status_code == 400
    assert FEEDBACK_NEEDS_PROVENANCE in refusal.content.decode()
    assert not MatterExternalPosition.objects.filter(matter=normal_matter).exists()
    # The refusal reopens `Lisa tagasiside`, not the start form, with the text.
    assert _checked(refusal.content.decode(), "kaasamine-tagasiside-valik")
    assert "Kelle kohta?" in _reply_form(refusal.content.decode())

    saved = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"provenance": ExternalPositionProvenance.RECEIVED.value, "summary": "Kelle kohta?"},
        headers={"HX-Request": "true"},
    )

    assert saved.status_code == 200
    (position,) = MatterExternalPosition.objects.filter(matter=normal_matter)
    assert position.engagement_id is None
    for round_ in (first, second):
        round_.refresh_from_db()
        assert round_.has_open_feedback_wait, round_.title


def test_g_a_foreign_round_is_not_accepted(signed_in, normal_matter, specialist):
    _round(normal_matter, specialist, "Avatud küsitlus")
    foreign = _round(factories.MatterFactory(owner=specialist), specialist, "Teise teema küsitlus")

    response = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"engagement": str(foreign.pk), "summary": "Vale voor"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 400
    assert not MatterExternalPosition.objects.exists()


def test_g_a_completed_round_takes_a_later_answer(signed_in, normal_matter, specialist):
    """Was refused until docs/adr/0167 §2 (owner decision D8): a later answer
    belongs to the consultation it answers, and the closure stays as it was."""
    closed = _round(normal_matter, specialist, "Lõpetatud küsitlus")
    complete_engagement_feedback(engagement=closed, actor=specialist)
    closed.refresh_from_db()
    closed_at = closed.feedback_closed_at

    response = signed_in.post(
        reverse("matters:add_engagement_reply", kwargs={"pk": normal_matter.pk}),
        {"engagement": str(closed.pk), "summary": "Hiline vastus"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    (position,) = MatterExternalPosition.objects.filter(matter=normal_matter)
    assert position.engagement_id == closed.pk
    closed.refresh_from_db()
    assert closed.feedback_closed_at == closed_at


def test_h_lopeta_kaasamine_is_unchanged(signed_in, normal_matter, specialist):
    round_ = _round(normal_matter, specialist, "Liikmete küsitlus")

    body = _detail(signed_in, normal_matter)

    assert (
        reverse(
            "matters:complete_engagement_feedback",
            kwargs={"pk": normal_matter.pk, "engagement_id": round_.pk},
        )
        in body
    )

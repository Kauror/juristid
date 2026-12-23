"""`PRAEGUNE TEGEVUS` and `LISA TEEMALE`, rule by rule.

The reasoning is `docs/adr/0075`. Three claims are asserted here and everything
else follows from them:

1. **Saving the result of the current task completes it.** One operation, one
   button, no `Märgi tehtuks` — and no order in which half of it can happen.
2. **Every other write begins by saying what it is.** Seven choices, seven
   small forms, seven saves, seven endpoints. A refused one refuses itself and
   nothing else.
3. **A file supports an exact record**, not the Matter at large and not a
   guess reconstructed later from a timestamp or a filename.

The domain underneath is unchanged. Where a canonical rule is asserted here it
is because the surface that reaches it moved, not because the rule did.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.documents.links import DocumentLink
from app.documents.models import Document
from app.intelligence.enums import WorkVictoryStatus
from app.intelligence.models import MatterEffectiveDate, MatterImportantDate, MatterWorkVictory
from app.matters import workspace
from app.matters.closure_services import close_matter
from app.matters.locks import CLOSED_MATTER_REFUSAL
from app.matters.models import Entry, MatterEngagement, MatterProceduralDevelopment
from app.matters.timeline import matter_timeline
from app.workflow.enums import ActionKind, ActionStatus, DatePrecision, DateSemantics
from app.workflow.models import NextAction
from app.workflow.services import set_next_action
from tests import factories
from tests.marge import file_marge
from tests.refusals import refused

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _detail(client, matter) -> str:
    return client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()


def _action(matter, actor, *, text: str = "Vaata uus eelnõu versioon üle", days: int = 7):
    return set_next_action(
        matter=matter,
        text=text,
        kind=ActionKind.DO,
        date_semantics=DateSemantics.DEADLINE,
        target_date=timezone.localdate() + timedelta(days=days),
        actor=actor,
    )


def _victory(change: str = "Üleminekuaeg pikendati") -> dict[str, str]:
    """A `+ Töövõit` payload that would save.

    The date is not incidental. A new win states when it was won — nothing is
    defaulted and an empty box is refused — so every test here that is about
    something else (the files, the lock, the audit trail, the panel that
    reopens) needs a saveable one.

    One day, and no `Täpsus`: a töövõit is something Koda achieved and the
    organisation should be able to say when it happened, so the four-way
    precision group is off this panel (docs/adr/0079 §10, docs/adr/0097 §7).
    """
    return {"victory_change": change, "victory_date": "19.09.2026"}


def _pdf(name: str = "koond.pdf", body: bytes = b"%PDF-1.4 sisu") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, body, content_type="application/pdf")


def _post(client, route, matter, payload, files=None):
    data = dict(payload)
    if files:
        data["attachments"] = files
    return client.post(
        reverse(route, kwargs={"pk": matter.pk}),
        data,
        headers={"HX-Request": "true"},
    )


def _finish(client, matter, action, body="<p>Vaatasin versiooni üle.</p>", files=None):
    return _post(
        client,
        "matters:complete_current_action",
        matter,
        {"action_id": str(action.pk), "body": body},
        files=files,
    )


def _zone(body: str) -> str:
    return body[body.index('id="praegune-tegevus"') : body.index('id="ajajoon"')]


# ===========================================================================
# A — the current action renders, and offers exactly one way to finish it
# ===========================================================================


def test_the_current_action_renders_its_own_text_and_date(signed_in, normal_matter, specialist):
    action = _action(normal_matter, specialist)

    zone = _zone(_detail(signed_in, normal_matter))

    assert "Vaata uus eelnõu versioon üle" in zone
    assert action.display_date in zone
    assert "Mida tegid?" in zone
    assert zone.count('class="curact__form"') == 1


def test_there_is_exactly_one_save_and_no_separate_completion_control(
    signed_in, normal_matter, specialist
):
    """**The decision this round exists to make.** Saving the result *is* the
    completion, so there is nothing else on the page that completes."""
    _action(normal_matter, specialist)

    zone = _zone(_detail(signed_in, normal_matter))
    # From the completion form's own opening tag to its own closing one. `Muuda`
    # sits above it with a form of its own, which is a different operation.
    completion = zone[zone.index('class="curact__form"') :]
    completion = completion[: completion.index("</form>")]

    assert completion.count('type="submit"') == 1
    assert "Salvesta" in completion
    # `✓ Tehtud` only opens this form (docs/adr/0133 §4): since UI-10 a
    # `type="button"` toggle in the step's toolbar — not a submit, not a
    # request, and nothing that completes by itself.
    assert re.search(
        r'<button type="button" class="disclosure-chip curact__donechip curact__tool" '
        r'id="tehtud-nupp"\s+data-curact-toggle aria-controls="tehtud"',
        zone,
    )
    assert 'type="submit" class="disclosure-chip' not in zone
    for gone in ("Märgi tehtuks", "/valmis/"):
        assert gone not in zone, gone


def test_the_action_is_named_by_the_form_rather_than_found_by_the_server(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)

    zone = _zone(_detail(signed_in, normal_matter))

    assert f'name="action_id" value="{action.pk}"' in zone


# ===========================================================================
# B — one save writes the entry, its files and the completion
# ===========================================================================


def test_saving_the_result_writes_one_entry_and_completes_that_action(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)

    response = _finish(signed_in, normal_matter, action)

    assert response.status_code == 200
    entries = list(Entry.objects.filter(matter=normal_matter))
    assert len(entries) == 1
    assert "Vaatasin versiooni üle." in entries[0].body

    action.refresh_from_db()
    assert action.status == ActionStatus.COMPLETED
    assert action.ended_by == specialist
    # **No new step is opened for them.** They may have finished what they
    # needed to do; the next one is a deliberate act (brief §7).
    assert NextAction.objects.filter(matter=normal_matter, status=ActionStatus.OPEN).count() == 0


def test_the_completed_action_is_no_longer_the_current_one_after_a_refresh(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)
    _finish(signed_in, normal_matter, action)

    body = _detail(signed_in, normal_matter)

    assert "Järgmine tegevus on määramata" in body
    assert "Mida tegid?" not in body
    # `+ Järgmine tegevus` was the launcher's second chip and is gone: the one
    # ordinary way to set a next step is `PRAEGUNE TEGEVUS → + Lisa tegevus`
    # (docs/adr/0126 §1). `+ Märge · Tavaline`'s `Märgi järgmiseks tegevuseks`
    # was the other until `Tavaline` left `+ Lisa` on 2026-10-07
    # (docs/adr/0143).
    assert "+ Järgmine tegevus" not in body
    zone = body[body.index('id="praegune-tegevus"') :]
    assert 'id="lisa-jargmine"' in zone
    assert "+ Lisa tegevus" in zone
    assert 'name="as_next_step"' not in body
    assert 'name="next_text"' not in body
    # The result is in the chronology.
    assert "Vaatasin versiooni üle." in body


# ===========================================================================
# C — a description is required, and nothing is invented in its place
# ===========================================================================


def test_a_blank_description_is_refused_and_the_action_stays_open(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)

    response = _finish(signed_in, normal_matter, action, body="")

    assert response.status_code == 400
    assert "Kirjelda, mida tegid." in response.content.decode()
    assert not Entry.objects.filter(matter=normal_matter).exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


def test_an_empty_rich_text_paragraph_is_a_blank_description(signed_in, normal_matter, specialist):
    """`<p></p>` is a non-empty string and an empty sentence. The editor posts
    one from an untouched box, and accepting it would create an entry with no
    content."""
    action = _action(normal_matter, specialist)

    response = _finish(signed_in, normal_matter, action, body="<p></p>")

    assert response.status_code == 400
    assert not Entry.objects.filter(matter=normal_matter).exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


def test_a_file_does_not_stand_in_for_the_description(signed_in, normal_matter, specialist):
    """An upload is supplementary evidence. Filing "koond.pdf" as an account of
    what somebody did is the application putting words in a lawyer's mouth."""
    action = _action(normal_matter, specialist)

    response = _finish(signed_in, normal_matter, action, body="", files=[_pdf()])

    assert response.status_code == 400
    assert not Entry.objects.filter(matter=normal_matter).exists()
    assert not Document.objects.filter(matter=normal_matter).exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


# ===========================================================================
# D — a refused upload leaves nothing behind
# ===========================================================================


def test_a_refused_upload_leaves_no_entry_no_document_and_an_open_action(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)
    bad = SimpleUploadedFile("arvamus.exe", b"MZ mitte pdf", content_type="application/pdf")

    response = _finish(signed_in, normal_matter, action, files=[bad])

    assert response.status_code == 400
    assert not Entry.objects.filter(matter=normal_matter).exists()
    assert not Document.objects.filter(matter=normal_matter).exists()
    assert not DocumentLink.objects.exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


def test_the_second_of_three_files_being_refused_takes_the_whole_save_with_it(
    signed_in, normal_matter, specialist
):
    """Not a fact standing there claiming evidence and holding one file."""
    action = _action(normal_matter, specialist)
    files = [
        _pdf("esimene.pdf"),
        SimpleUploadedFile("teine.exe", b"MZ", content_type="application/pdf"),
        _pdf("kolmas.pdf"),
    ]

    response = _finish(signed_in, normal_matter, action, files=files)

    assert response.status_code == 400
    assert not Entry.objects.filter(matter=normal_matter).exists()
    assert not Document.objects.filter(matter=normal_matter).exists()
    assert not DocumentLink.objects.exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


# ===========================================================================
# E — the stale tab
# ===========================================================================


def test_a_stale_action_id_does_not_complete_the_action_that_replaced_it(
    signed_in, normal_matter, specialist
):
    """Tab A shows action X. Tab B replaces it with Y. Tab A presses Salvesta.

    Y must not be completed, and nothing at all may be written: Tab A's author
    is describing work on a task that is no longer anybody's (brief §6).
    """
    stale = _action(normal_matter, specialist, text="Vana ülesanne")
    fresh = _action(normal_matter, specialist, text="Uus ülesanne")
    stale.refresh_from_db()
    assert stale.status == ActionStatus.SUPERSEDED

    response = _finish(signed_in, normal_matter, stale)

    assert response.status_code == 400
    assert workspace.STALE_ACTION_REFUSAL in response.content.decode()
    fresh.refresh_from_db()
    assert fresh.status == ActionStatus.OPEN
    stale.refresh_from_db()
    assert stale.status == ActionStatus.SUPERSEDED
    assert not Entry.objects.filter(matter=normal_matter).exists()


def test_the_refusal_returns_the_fresh_workspace_state(signed_in, normal_matter, specialist):
    stale = _action(normal_matter, specialist, text="Vana ülesanne")
    _action(normal_matter, specialist, text="Uus ülesanne")

    html = _finish(signed_in, normal_matter, stale).content.decode()

    assert "Uus ülesanne" in html
    assert 'id="praegune-tegevus"' in html


def test_an_action_the_reader_may_not_see_is_not_completable(
    client, normal_matter, specialist, reader
):
    """404, not a refusal that confirms the identifier names something."""
    action = _action(normal_matter, specialist)
    client.force_login(reader)

    response = _finish(client, normal_matter, action)

    assert response.status_code in (302, 404)
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


# ===========================================================================
# F — a double submit
# ===========================================================================


def test_a_double_submit_produces_exactly_one_completion_and_one_result(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)

    first = _finish(signed_in, normal_matter, action)
    second = _finish(signed_in, normal_matter, action)

    assert first.status_code == 200
    assert second.status_code == 400
    assert Entry.objects.filter(matter=normal_matter).count() == 1
    action.refresh_from_db()
    assert action.status == ActionStatus.COMPLETED


# ===========================================================================
# G — no current action
# ===========================================================================


def test_with_no_current_action_there_is_no_completion_form(signed_in, normal_matter):
    body = _detail(signed_in, normal_matter)

    assert "Järgmine tegevus on määramata" in body
    assert "Mida tegid?" not in body
    assert 'name="action_id"' not in body
    assert "+ Järgmine tegevus" not in body


def test_while_a_step_is_open_the_launcher_offers_muuda_instead(
    signed_in, normal_matter, specialist
):
    """At most one open `NextAction`, and therefore one control for it.

    `Muuda` beside the task, which is the only shape this control takes now:
    the launcher's chip is gone whether or not a step is open
    (docs/adr/0097 §8.2).
    """
    _action(normal_matter, specialist)

    body = _detail(signed_in, normal_matter)

    assert "+ Järgmine tegevus" not in body
    assert "Muuda" in _zone(body)
    # Prefilled, because it is an editor rather than a second empty form.
    assert 'value="Vaata uus eelnõu versioon üle"' in body


def test_muuda_supersedes_rather_than_completes(signed_in, normal_matter, specialist):
    action = _action(normal_matter, specialist)

    response = signed_in.post(
        reverse("matters:set_action", kwargs={"pk": normal_matter.pk}),
        {
            "action_id": str(action.pk),
            "text": "Hoopis midagi muud",
            "target_date": "20.10.2026",
        },
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    action.refresh_from_db()
    assert action.status == ActionStatus.SUPERSEDED
    assert action.status != ActionStatus.COMPLETED
    current = NextAction.objects.get(matter=normal_matter, status=ActionStatus.OPEN)
    assert current.text == "Hoopis midagi muud"
    # Changing the task is not recording that it was done.
    assert not Entry.objects.filter(matter=normal_matter).exists()


# ===========================================================================
# LISA TEEMALE — four families, and one save per intention
# ===========================================================================


def test_the_launcher_offers_its_choices_and_opens_none_of_them(signed_in, normal_matter):
    """Four peers, the distinctions asked second inside the one chosen, and
    the one control that ends the file rather than adding to it.

    It was thirteen chips in this row. Every one of them was a truthful
    distinction and the row was still wrong, because the lawyer in front of it
    does not have a record type in mind (docs/adr/0097 §8). What is asserted
    here is the shape after that: the four top-level chips carry a `+`, the
    sub-choices inside two of them do not, and nothing is open until somebody
    chooses.

    `Lõpeta teema` stands at the end of the row, apart: retired by
    docs/adr/0131 §11 and restored by its amendment of 2026-10-25, because Koda
    can finish a file whatever its `Hetkeseis`.
    """
    body = _detail(signed_in, normal_matter)
    zone = body[
        body.index('id="lisa-teemale"') : body.index("</section>", body.index('id="lisa-teemale"'))
    ]

    # `+ Koja arvamus / kohtumine` was `+ Arvamus / tagasiside` until 2026-10-17.
    for chip in ("+ Lisa", "+ Kaasamine", "+ Koja arvamus / kohtumine", "+ Ülevaade / uudis"):
        assert chip in zone, chip
    for choice in (
        # `Tavaline` left `+ Lisa` on 2026-10-07 (docs/adr/0143).
        "Arvamuse tähtaeg",
        "Oluline tähtaeg",
        "Jõustumine",
        "Töövõit",
        # `+ Väline seisukoht` became two chips in docs/adr/0091 §3, and the
        # two became one form again under `+ Kaasamine` in docs/adr/0170,
        # which asks the provenance the chips used to fix.
        "Alusta kaasamist",
        "Lisa tagasiside",
        "Koja arvamus",
        "Kohtumine / arutelu",
    ):
        assert f">{choice}<" in zone, choice
    for retired in ("Meile saadetud tagasiside", "Teiste arvamus"):
        assert f">{retired}<" not in zone, retired

    # Not peers of the four, and not in this zone at all.
    for gone in ("+ Järgmine tegevus", "+ Menetluse areng", "+ Menetluse link"):
        assert gone not in zone, gone

    # The closing chip, last and without a `+`: it ends rather than adds.
    assert "+ Lõpeta teema" not in zone
    assert ">Sulge teema</label>" in zone
    assert zone.index(">Sulge teema</label>") > zone.index("+ Ülevaade / uudis")

    assert 'cx-panel" open' not in zone
    # Eight capture operations, eight saves. Nine until docs/adr/0170: the two
    # feedback chips under `+ Arvamus / tagasiside` left (§5), and `Lisa
    # tagasiside` — drawn on a Matter with no round as an empty state with no
    # save — is now always the form, because it records positions that answer
    # no round too (§2). There is no shared save left, and
    # closure's own went with `+ Lõpeta teema` (docs/adr/0131 §11).
    #
    # The organisation picker inside each feedback panel contributes no
    # `type="submit"`: its `+` is an explicit `type="button"`, precisely so that
    # naming a body the catalogue does not hold cannot submit the panel
    # (docs/adr/0073, `organisation_picker.html`).
    # Nine: `+ Lisa · Muu` joined (docs/adr/0097) and docs/adr/0170 removed two
    # feedback saves and made `Lisa tagasiside` always a form. Ten since
    # `Kohtumine / arutelu` (docs/adr/0097, amendment of 2026-10-17), and
    # eleven with `Lõpeta teema`'s own (docs/adr/0131, amendment of 2026-10-25).
    # Twelve with `+ Lisa tegevus`, the row's first choice since UI-09.
    assert zone.count('type="submit"') == 12
    assert "composer__actions" not in zone


def test_a_marge_writes_an_entry_and_leaves_the_current_step_alone(
    signed_in, normal_matter, specialist
):
    """«Ministeerium helistas» while the task that is open stays open.

    The record is a `MatterProceduralDevelopment` rather than an `Entry` since
    docs/adr/0097 §6: one visible control, one record type, and the record type
    is the structured one because a projection needs a title it did not have to
    parse. What this test is about — that writing a note touches the open step
    not at all — is unchanged.
    """
    action = _action(normal_matter, specialist)

    # INV-04: the `Märge` through its form and use case (tests/marge.py) — the
    # route that took it had no page and is gone.
    filed = file_marge(
        matter=normal_matter,
        author=specialist,
        data={"title": "Ministeerium helistas.", "occurred_on": "19.09.2026"},
    )

    assert filed.stored, filed.errors or filed.error
    assert MatterProceduralDevelopment.objects.filter(matter=normal_matter).count() == 1
    assert not Entry.objects.filter(matter=normal_matter).exists()
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN
    assert NextAction.objects.filter(matter=normal_matter).count() == 1


def test_a_next_action_is_created_with_what_and_when_and_nothing_else(signed_in, normal_matter):
    response = signed_in.post(
        reverse("matters:set_action", kwargs={"pk": normal_matter.pk}),
        {"text": "Kontrollida, kas ministeerium vastas", "target_date": "20.10.2026"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    action = NextAction.objects.get(matter=normal_matter)
    assert action.text == "Kontrollida, kas ministeerium vastas"
    assert action.kind == ActionKind.DO
    assert action.date_semantics == DateSemantics.DEADLINE
    assert action.date_precision == DatePrecision.EXACT


def test_a_next_action_without_a_date_is_saved(signed_in, normal_matter):
    """docs/adr/0106. «Kontrollida, kas ministeerium vastas» is a whole step."""
    response = signed_in.post(
        reverse("matters:set_action", kwargs={"pk": normal_matter.pk}),
        {"text": "Kontrollida", "target_date": ""},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    action = NextAction.objects.get(matter=normal_matter)
    assert action.text == "Kontrollida"
    assert action.target_date is None
    assert action.kind == ActionKind.DO
    assert action.date_semantics == DateSemantics.DEADLINE
    # The page says so in words rather than leaving the cell blank.
    assert "Kuupäev määramata" in response.content.decode()


def test_a_date_with_no_next_action_is_refused_on_the_sentence(signed_in, normal_matter):
    response = signed_in.post(
        reverse("matters:set_action", kwargs={"pk": normal_matter.pk}),
        {"text": "", "target_date": "20.10.2026"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 400
    assert "Kirjuta järgmine tegevus." in response.content.decode()
    assert not NextAction.objects.filter(matter=normal_matter).exists()


def test_an_engagement_keeps_null_and_zero_apart(signed_in, normal_matter, specialist):
    """Blank means *nobody counted*; `0` means *nobody answered*. Two facts.

    `Alusta kaasamist` writes no count since docs/adr/0142 — a round starts
    uncounted — and the count is given on the round, where zero stays zero.
    """
    from app.matters.engagement_services import correct_engagement, engagement_revision_token

    for title in ("Liikmed", "Töögrupp"):
        _post(
            signed_in,
            "matters:add_engagement_compact",
            normal_matter,
            {"audience": title, "response_count": "5"},
        )
    counted = MatterEngagement.objects.get(title="Töögrupp")
    correct_engagement(
        engagement=counted,
        title=counted.title,
        response_count=0,
        actor=specialist,
        expected_revision=engagement_revision_token(counted),
    )

    uncounted = MatterEngagement.objects.get(title="Liikmed")
    counted.refresh_from_db()
    assert uncounted.response_count is None
    assert counted.response_count == 0


def test_an_important_date_creates_no_next_action(signed_in, normal_matter):
    response = _post(
        signed_in,
        "matters:add_important_date",
        normal_matter,
        {
            "deadline_title": "Kooskõlastusringi lõpp",
            "deadline_date": "30.09.2026",
            "deadline_precision": "EXACT",
        },
    )

    assert response.status_code == 200
    record = MatterImportantDate.objects.get(matter=normal_matter)
    assert record.title == "Kooskõlastusringi lõpp"
    assert not NextAction.objects.filter(matter=normal_matter).exists()


def test_a_commencement_is_a_canonical_effective_date(signed_in, normal_matter):
    response = _post(
        signed_in,
        "matters:add_effective_date",
        normal_matter,
        {"effective_title": "Pakendiseaduse muudatused", "effective_on": "1.1.2027"},
    )

    assert response.status_code == 200
    record = MatterEffectiveDate.objects.get(matter=normal_matter)
    assert record.description == "Pakendiseaduse muudatused"
    assert record.date_precision == DatePrecision.EXACT


def test_a_work_victory_is_confirmed_and_closes_nothing(signed_in, normal_matter, specialist):
    action = _action(normal_matter, specialist)

    response = _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
    )

    assert response.status_code == 200
    victory = MatterWorkVictory.objects.get(matter=normal_matter)
    assert victory.status == WorkVictoryStatus.CONFIRMED
    normal_matter.refresh_from_db()
    assert normal_matter.is_open
    action.refresh_from_db()
    assert action.status == ActionStatus.OPEN


def test_closing_writes_a_closure_and_fabricates_nothing(signed_in, normal_matter, specialist):
    """Closing is a `Hetkeseis` since docs/adr/0131 §10: «Rohkem ei tegele».

    Through the header's `Hetkeseis` (`update_field`), the real door for a
    stage that closes the file (INV-04: `add_note` is gone).
    """
    from app.matters.closure_work import live_work_at_closure
    from app.matters.matter_edit_services import matter_field_revision
    from app.workflow.models import StageVocabulary

    action = _action(normal_matter, specialist)

    response = signed_in.post(
        reverse("matters:update_field", kwargs={"pk": normal_matter.pk, "field": "stage"}),
        {
            "stage": str(StageVocabulary.objects.get(key="monitoring_stopped").pk),
            "revision": matter_field_revision(normal_matter, "stage"),
            # The open step ends with the closure; the person confirms it (ADR 0152).
            # Bound to that work: the digest its warning names (docs/adr/0152 §7).
            "confirm_follow_up_closure": live_work_at_closure(normal_matter).digest,
        },
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    normal_matter.refresh_from_db()
    assert not normal_matter.is_open
    assert normal_matter.disposition == "MONITORING_STOPPED"
    # Nothing invented from a closure.
    assert not MatterWorkVictory.objects.filter(matter=normal_matter).exists()
    assert not normal_matter.submissions.exists()
    assert not Document.objects.filter(matter=normal_matter).exists()
    # The open step is ended through the closure's own domain logic.
    action.refresh_from_db()
    assert action.status == ActionStatus.CANCELLED


def test_one_invalid_form_changes_nothing_in_another_unopened_operation(signed_in, normal_matter):
    """A refused Töövõit is a refused Töövõit. Under the composer's shared save
    it could take a note down with it, and an opened-but-unanswered panel could
    be written by a save meant for something else (docs/adr/0075 §2)."""
    response = _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        {
            "victory_change": "",
            # Values belonging to other operations, posted at this endpoint.
            "body": "<p>Marge, mida keegi ei palunud.</p>",
            "disposition": "INITIATIVE_WITHDRAWN",
            "audience": "Liikmed",
            "effective_title": "Midagi",
            "effective_on": "1.1.2027",
        },
    )

    assert response.status_code == 400
    assert not MatterWorkVictory.objects.filter(matter=normal_matter).exists()
    assert not Entry.objects.filter(matter=normal_matter).exists()
    assert not MatterEngagement.objects.filter(matter=normal_matter).exists()
    assert not MatterEffectiveDate.objects.filter(matter=normal_matter).exists()
    normal_matter.refresh_from_db()
    assert normal_matter.is_open


def test_a_valid_save_writes_only_its_own_record(signed_in, normal_matter):
    """The other half of the same rule: a Töövõit save carrying somebody's
    stray closure and note fields writes a Töövõit and nothing else."""
    response = _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        {
            **_victory(),
            "body": "<p>Marge, mida keegi ei palunud.</p>",
            "disposition": "INITIATIVE_WITHDRAWN",
            "audience": "Liikmed",
        },
    )

    assert response.status_code == 200
    assert MatterWorkVictory.objects.filter(matter=normal_matter).count() == 1
    assert not Entry.objects.filter(matter=normal_matter).exists()
    assert not MatterEngagement.objects.filter(matter=normal_matter).exists()
    normal_matter.refresh_from_db()
    assert normal_matter.is_open


def test_a_closed_matter_offers_no_workspace_and_stays_readable(
    signed_in, normal_matter, specialist
):
    from app.matters.closure_services import close_matter
    from app.matters.entry_services import add_entry

    add_entry(matter=normal_matter, body="<p>Varasem töö.</p>", author=specialist)
    close_matter(matter=normal_matter, disposition="INITIATIVE_WITHDRAWN", actor=specialist)

    body = _detail(signed_in, normal_matter)

    assert "Mida tegid?" not in body
    assert 'id="lisa-teemale"' not in body
    assert "Teema on suletud." in body
    assert "Varasem töö." in body, "the chronology still reads"


# ===========================================================================
# FILES — this file belongs to THIS record
# ===========================================================================


def _links_for(**target) -> list[DocumentLink]:
    return list(DocumentLink.objects.filter(**target).select_related("document"))


def _names(links) -> list[str]:
    return sorted(link.document.title for link in links)


def test_a_current_action_result_carries_its_files_and_they_belong_to_the_entry(
    signed_in, normal_matter, specialist
):
    action = _action(normal_matter, specialist)

    _finish(
        signed_in,
        normal_matter,
        action,
        files=[_pdf("kiri.pdf"), _pdf("lisa.pdf", b"%PDF-1.4 teine")],
    )

    entry = Entry.objects.get(matter=normal_matter)
    links = _links_for(entry=entry)
    assert _names(links) == ["kiri.pdf", "lisa.pdf"]
    # Ordinary evidence: the documents are on the Matter and readable from
    # Dokumendid like any other.
    assert Document.objects.filter(matter=normal_matter).count() == 2
    for link in links:
        assert link.document.current_version is not None


def test_a_marge_carries_its_own_files(normal_matter, specialist):
    # INV-04: through the `Märge`'s form and use case (tests/marge.py).
    file_marge(
        matter=normal_matter,
        author=specialist,
        data={
            "title": "Ministeerium helistas.",
            "occurred_on": "19.09.2026",
            "attachments": [_pdf("teade.pdf")],
        },
    )

    record = MatterProceduralDevelopment.objects.get(matter=normal_matter)
    assert _names(_links_for(procedural_development=record)) == ["teade.pdf"]


def test_an_engagement_carries_its_replies(signed_in, normal_matter):
    """The replies arrive through `Lisa tagasiside` (docs/adr/0142): the received-
    feedback record tied to the round carries them, and saving it finishes the
    round (owner's decision, 2026-10-07)."""
    _post(signed_in, "matters:add_engagement_compact", normal_matter, {"audience": "Liikmed"})
    engagement = MatterEngagement.objects.get(matter=normal_matter)

    _post(
        signed_in,
        "matters:add_engagement_reply",
        normal_matter,
        {"engagement": str(engagement.pk), "summary": "Kaks vastust."},
        files=[_pdf("vastus1.pdf"), _pdf("vastus2.pdf", b"%PDF-1.4 kaks")],
    )

    reply = engagement.external_positions.get()
    assert _names(_links_for(external_position=reply)) == ["vastus1.pdf", "vastus2.pdf"]
    engagement.refresh_from_db()
    assert not engagement.has_open_feedback_wait


def test_an_important_date_carries_the_letter_that_announced_it(signed_in, normal_matter):
    _post(
        signed_in,
        "matters:add_important_date",
        normal_matter,
        {
            "deadline_title": "Kooskõlastusringi lõpp",
            "deadline_date": "30.09.2026",
            "deadline_precision": "EXACT",
        },
        files=[_pdf("teade.pdf")],
    )

    record = MatterImportantDate.objects.get(matter=normal_matter)
    assert _names(_links_for(important_date=record)) == ["teade.pdf"]


def test_a_commencement_carries_the_act(signed_in, normal_matter):
    _post(
        signed_in,
        "matters:add_effective_date",
        normal_matter,
        {"effective_title": "Pakendiseaduse muudatused", "effective_on": "1.1.2027"},
        files=[_pdf("seadus.pdf")],
    )

    record = MatterEffectiveDate.objects.get(matter=normal_matter)
    assert _names(_links_for(effective_date=record)) == ["seadus.pdf"]


def test_a_work_victory_carries_its_evidence(signed_in, normal_matter):
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("toend.pdf")],
    )

    victory = MatterWorkVictory.objects.get(matter=normal_matter)
    assert _names(_links_for(work_victory=victory)) == ["toend.pdf"]


def test_two_facts_seconds_apart_with_the_same_filename_keep_their_own_file(
    signed_in, normal_matter
):
    """The adversarial case the whole link table exists for.

    Two work victories recorded moments apart, each with a file called
    `toend.pdf`. Nothing about a timestamp, an ordering or a filename can tell
    them apart afterwards — the relationship has to have been written down
    (docs/adr/0075 §5).
    """
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory("Esimene võit"),
        files=[_pdf("toend.pdf", b"%PDF-1.4 esimene")],
    )
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory("Teine võit"),
        files=[_pdf("toend.pdf", b"%PDF-1.4 teine")],
    )

    first = MatterWorkVictory.objects.get(matter=normal_matter, title="Esimene võit")
    second = MatterWorkVictory.objects.get(matter=normal_matter, title="Teine võit")
    first_links = _links_for(work_victory=first)
    second_links = _links_for(work_victory=second)

    assert len(first_links) == 1
    assert len(second_links) == 1
    assert first_links[0].document_id != second_links[0].document_id
    assert first_links[0].document.current_version.sha256 != (
        second_links[0].document.current_version.sha256
    )


def test_two_files_with_the_same_name_on_one_fact_are_two_documents(normal_matter, specialist):
    # INV-04: through the `Märge`'s form and use case (tests/marge.py).
    file_marge(
        matter=normal_matter,
        author=specialist,
        data={
            "title": "Kaks faili.",
            "occurred_on": "19.09.2026",
            "attachments": [_pdf("sama.pdf", b"%PDF-1.4 a"), _pdf("sama.pdf", b"%PDF-1.4 b")],
        },
    )

    record = MatterProceduralDevelopment.objects.get(matter=normal_matter)
    links = _links_for(procedural_development=record)
    assert len(links) == 2
    assert len({link.document_id for link in links}) == 2


def test_a_document_cannot_be_linked_to_a_record_on_another_matter(specialist):
    """The refusal that keeps a link inside one file. Enforced at the one
    service that creates links, because a CHECK constraint sees a single row
    and cannot follow a foreign key (docs/adr/0075 §6)."""
    from app.documents.services import create_document, link_document_to_record
    from app.matters.entry_services import add_entry

    matter_a = factories.MatterFactory(owner=specialist)
    matter_b = factories.MatterFactory(owner=specialist)
    document = create_document(matter=matter_a, title="a.pdf", created_by=specialist)
    entry_on_b = add_entry(matter=matter_b, body="<p>B teema.</p>", author=specialist)

    with refused("Dokumendi ja kirje teema peavad olema samad."):
        link_document_to_record(document=document, record=entry_on_b, actor=specialist)

    assert not DocumentLink.objects.exists()


def test_linking_the_same_pair_twice_writes_one_row(specialist):
    from app.documents.services import create_document, link_document_to_record
    from app.matters.entry_services import add_entry

    matter = factories.MatterFactory(owner=specialist)
    document = create_document(matter=matter, title="a.pdf", created_by=specialist)
    entry = add_entry(matter=matter, body="<p>Sisu.</p>", author=specialist)

    link_document_to_record(document=document, record=entry, actor=specialist)
    link_document_to_record(document=document, record=entry, actor=specialist)

    assert DocumentLink.objects.filter(entry=entry).count() == 1


def test_a_link_may_not_name_two_records_or_none(specialist):
    """The database refuses it, whatever a future caller believes."""
    from django.db import IntegrityError, transaction

    from app.documents.services import create_document
    from app.matters.engagement_services import add_engagement
    from app.matters.entry_services import add_entry

    matter = factories.MatterFactory(owner=specialist)
    document = create_document(matter=matter, title="a.pdf", created_by=specialist)
    entry = add_entry(matter=matter, body="<p>Sisu.</p>", author=specialist)
    engagement = add_engagement(matter=matter, kind="SURVEY", title="Liikmed", actor=specialist)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentLink.objects.create(document=document)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentLink.objects.create(document=document, entry=entry, engagement=engagement)


# ===========================================================================
# The chronology shows associated files, and adds no row for them
# ===========================================================================


def test_a_fact_file_reads_on_the_facts_own_row_and_adds_none(signed_in, normal_matter, specialist):
    """A file is not a chronology event. Two PDFs on a Töövõit is one act and
    one row, with the files under it (brief §25)."""
    before, _ = matter_timeline(matter=normal_matter, user=specialist)
    baseline = len(before)

    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("toend.pdf"), _pdf("teine.pdf", b"%PDF-1.4 kaks")],
    )

    items, _ = matter_timeline(matter=normal_matter, user=specialist)
    assert len(items) == baseline + 1, "one row for one act, whatever it carried"

    row = next(item for item in items if item.milestone and item.milestone.what == "Töövõit")
    assert sorted(file.label for file in row.files) == ["teine.pdf", "toend.pdf"]
    # And no row of its own for the evidence.
    assert not [item for item in items if item.summary_verbs == ("lisas dokumendi",)]


def test_the_associated_file_is_a_link_on_the_rendered_row(signed_in, normal_matter, specialist):
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("toend.pdf")],
    )

    body = _detail(signed_in, normal_matter)
    chronology = body[body.index('id="ajalugu-loend"') :]

    assert 'class="uxtl__file"' in chronology
    assert "toend.pdf" in chronology


def test_an_entry_file_is_not_printed_twice_on_its_own_row(signed_in, normal_matter, specialist):
    """A note's attachment is both an evidence event on the note's operation
    and a link to the note. One line, one link."""
    action = _action(normal_matter, specialist)
    _finish(signed_in, normal_matter, action, files=[_pdf("kiri.pdf")])

    items, _ = matter_timeline(matter=normal_matter, user=specialist)
    row = next(item for item in items if item.is_entry)

    assert [file.label for file in row.files] == ["kiri.pdf"]


def test_a_restricted_document_contributes_its_link_to_a_reader_and_none_to_an_outsider(
    signed_in, normal_matter, specialist, reader, administrator
):
    """The link is readable only when **both** of its ends are.

    Since docs/adr/0181 a READER reads both ends, so gets the author's row; an
    administrator without a business role reads neither end, so no link.
    """
    from app.core.enums import Visibility
    from app.documents.links import DocumentLink

    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("saladus.pdf")],
    )
    document = Document.objects.get(matter=normal_matter)
    document.visibility_override = Visibility.RESTRICTED
    document.save(update_fields=["visibility_override"])

    items, _ = matter_timeline(matter=normal_matter, user=reader)
    row = next(item for item in items if item.milestone and item.milestone.what == "Töövõit")

    assert [file.label for file in row.files] == ["saladus.pdf"]
    assert not DocumentLink.objects.visible_to(administrator).exists()
    assert DocumentLink.objects.visible_to(reader).filter(document=document).exists()
    # And the author still sees it.
    mine, _ = matter_timeline(matter=normal_matter, user=specialist)
    theirs = next(item for item in mine if item.milestone and item.milestone.what == "Töövõit")
    assert [file.label for file in theirs.files] == ["saladus.pdf"]


def test_the_rendered_workspace_contains_no_duplicate_element_id(
    signed_in, normal_matter, specialist
):
    """**The guard `tests/test_ui_contract` structurally cannot be.**

    That one reads literal `id="…"` out of each template separately, which is
    the right check for markup somebody wrote. These ids are *generated*: nine
    forms render on one page and two of them call a field `body` while six call
    one `attachments`, so Django produced `id_body` twice and `id_attachments`
    six times — invalid HTML, a `<label for>` pointing at the wrong control, and
    `getElementById` answering whichever came first. The browser lane found it
    on a strict-mode locator; this is the assertion that keeps it found.
    """
    import re

    _action(normal_matter, specialist)
    body = _detail(signed_in, normal_matter)

    identifiers = re.findall(r'\sid="([^"{}]+)"', body)
    duplicates = sorted({value for value in identifiers if identifiers.count(value) > 1})
    assert not duplicates, f"the Teema page renders duplicate ids: {duplicates}"


def test_an_associated_file_is_still_an_ordinary_document_on_dokumendid(signed_in, normal_matter):
    """The association is additional, not a different kind of storage.

    A file that supports a work victory is evidence on this Matter like any
    other: it has a `Document`, an immutable version, a checksum, and a row on
    the Dokumendid tab. What the link adds is which fact it is the evidence
    *for* (docs/adr/0075 §6).
    """
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("toend.pdf")],
    )

    body = signed_in.get(
        reverse("matters:matter_documents", kwargs={"pk": normal_matter.pk})
    ).content.decode()

    assert "toend.pdf" in body
    document = Document.objects.get(matter=normal_matter)
    assert document.current_version is not None
    assert document.current_version.sha256


# ===========================================================================
# R2-02 — a closed Matter refuses a write, wherever the form came from
# ===========================================================================
#
# Wide QA held the Teema open in two tabs, closed it in one, and saved in the
# other. The save landed: new canonical content, written after the closure,
# through a form that had been rendered while the file was still open.
#
# The new workspace hides its forms on a fresh GET of a closed Matter, and that
# is right and it decides nothing. A browser holding the earlier page still has
# every field and every button on it, and its POST reaches a server with no
# memory of which page it came from. Visibility is not authorization and it is
# not business state; the only place the rule can hold is the write itself.
#
# So each of these opens a form while the Matter is open, closes it *elsewhere*
# — through the real service, as another tab or another person would — and then
# submits the form it was already holding.


def _close_elsewhere(matter, actor):
    """Close the Matter the way the other tab does: the domain service, confirmed
    there for any live work it ends (docs/adr/0152)."""
    from app.workflow.enums import Disposition

    close_matter(
        matter=matter,
        disposition=Disposition.COMPLETED,
        actor=actor,
        reason="QA",
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()
    return matter


#: Every `LISA TEEMALE` operation, as (route, payload, what it would have
#: written). `Lõpeta teema` is deliberately absent: closing is the act, and
#: `close_matter` answers a second attempt itself (tests/test_lopeta_teema.py).
#: `+ Märge` left with its route (INV-04); its refusal is asserted on its use
#: case in `test_a_stale_marge_is_refused_by_its_use_case` below.
STALE_WORKSPACE_WRITES = [
    (
        "matters:add_engagement_compact",
        {"kind": "SURVEY", "audience": "Liikmed", "response_count": ""},
        lambda m: MatterEngagement.objects.filter(matter=m).count(),
    ),
    (
        "matters:add_important_date",
        {
            "deadline_title": "Kooskõlastusringi lõpp",
            "deadline_date": "30.09.2026",
            "deadline_precision": "EXACT",
        },
        lambda m: MatterImportantDate.objects.filter(matter=m).count(),
    ),
    (
        "matters:add_effective_date",
        {"effective_title": "Pakendiseaduse muudatused", "effective_on": "1.1.2027"},
        lambda m: MatterEffectiveDate.objects.filter(matter=m).count(),
    ),
    (
        "matters:add_work_victory",
        _victory(),
        lambda m: MatterWorkVictory.objects.filter(matter=m).count(),
    ),
]


@pytest.mark.parametrize(
    ("route", "payload", "probe"),
    STALE_WORKSPACE_WRITES,
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_a_stale_add_form_writes_nothing_to_a_closed_matter(
    signed_in, specialist, normal_matter, route, payload, probe
):
    """B and C: every `LISA TEEMALE` operation, from a page rendered too early."""
    before = probe(normal_matter)
    _close_elsewhere(normal_matter, specialist)

    response = _post(signed_in, route, normal_matter, payload)

    assert response.status_code == 400, response.status_code
    assert probe(normal_matter) == before


def test_a_stale_marge_is_refused_by_its_use_case(specialist, normal_matter):
    """B and C for `+ Märge`, whose route went with INV-04: the use case refuses
    a closed Matter with the closed-Matter sentence and writes nothing."""
    _close_elsewhere(normal_matter, specialist)

    filed = file_marge(
        matter=normal_matter,
        author=specialist,
        data={"title": "Ministeerium helistas pärast sulgemist."},
    )

    assert not filed.stored
    assert filed.error == CLOSED_MATTER_REFUSAL
    assert not MatterProceduralDevelopment.objects.filter(matter=normal_matter).exists()


def test_a_stale_add_form_with_a_file_leaves_no_partial_evidence(
    signed_in, specialist, normal_matter
):
    """H. The fact is refused, so its evidence must not exist either.

    A `Document` and a `DocumentVersion` written beside a refused fact would be
    the worst of both: a file on a closed Matter supporting nothing, and an
    integrity report that cannot say what it was for.

    Through `+ Kaasamine` (`add_engagement_compact`), a real add form that
    carries files; it was the retired `add_note` until INV-04.
    """
    _close_elsewhere(normal_matter, specialist)

    response = _post(
        signed_in,
        "matters:add_engagement_compact",
        normal_matter,
        {"audience": "Liikmed"},
        files=[_pdf("hiline.pdf")],
    )

    assert response.status_code == 400
    assert Entry.objects.filter(matter=normal_matter).count() == 0
    assert MatterEngagement.objects.filter(matter=normal_matter).count() == 0
    assert Document.objects.filter(matter=normal_matter).count() == 0
    assert DocumentLink.objects.count() == 0


def test_a_stale_completion_form_cannot_finish_a_step_on_a_closed_matter(
    signed_in, specialist, normal_matter
):
    """E. Already protected before this round, and it stays protected.

    Closure cancels the open step through `end_open_action_for_closure`, so
    there is nothing left for the stale form to complete — and the refusal is
    the closed-Matter one rather than the stale-action one, because the guard
    now runs first.
    """
    action = _action(normal_matter, specialist)
    _close_elsewhere(normal_matter, specialist)

    response = _finish(signed_in, normal_matter, action)

    assert response.status_code == 400
    assert Entry.objects.filter(matter=normal_matter).count() == 0
    action.refresh_from_db()
    assert action.status != ActionStatus.COMPLETED


def test_a_stale_next_action_form_opens_no_step_on_a_closed_matter(
    signed_in, specialist, normal_matter
):
    """D. A closed file carrying an open instruction is the state this forbids."""
    _close_elsewhere(normal_matter, specialist)
    before = NextAction.objects.filter(matter=normal_matter, status=ActionStatus.OPEN).count()

    signed_in.post(
        reverse("matters:set_action", kwargs={"pk": normal_matter.pk}),
        {"text": "Helista ministeeriumi", "target_date": "30.09.2026"},
        headers={"HX-Request": "true"},
    )

    assert (
        NextAction.objects.filter(matter=normal_matter, status=ActionStatus.OPEN).count() == before
    )


def test_a_reopened_matter_accepts_writes_again(signed_in, specialist, normal_matter):
    """The refusal is about the state, not about the Matter."""
    from app.matters.closure_services import reopen_matter

    _close_elsewhere(normal_matter, specialist)
    reopen_matter(matter=normal_matter, actor=specialist, reason="Töö jätkub")
    normal_matter.refresh_from_db()

    # INV-04: a real route answers the reopened file (`add_note` is gone), and
    # the `Märge`'s own use case accepts it too.
    response = _post(
        signed_in, "matters:add_engagement_compact", normal_matter, {"audience": "Liikmed"}
    )

    assert response.status_code == 200, response.status_code
    assert MatterEngagement.objects.filter(matter=normal_matter).count() == 1
    filed = file_marge(
        matter=normal_matter,
        author=specialist,
        data={"title": "Jätkame.", "occurred_on": "19.09.2026"},
    )
    assert filed.stored, filed.errors or filed.error
    assert MatterProceduralDevelopment.objects.filter(matter=normal_matter).count() == 1


def test_the_refusal_is_stated_where_the_write_is_decided(specialist, normal_matter):
    """Not only through the routes: the services say it themselves.

    A view is one caller. The rule has to hold for an integration, a management
    command or a future surface that never renders a form at all.
    """
    _close_elsewhere(normal_matter, specialist)

    for call in (
        lambda: workspace.add_matter_engagement(
            matter=normal_matter, author=specialist, kind="SURVEY", audience="Liikmed"
        ),
        lambda: workspace.add_matter_work_victory(
            matter=normal_matter,
            author=specialist,
            title="Muudatus",
            period_date=date(2026, 1, 1),
            period_end=date(2026, 12, 31),
            date_precision="YEAR",
        ),
    ):
        with refused(CLOSED_MATTER_REFUSAL):
            call()

    assert Entry.objects.filter(matter=normal_matter).count() == 0
    assert MatterEngagement.objects.filter(matter=normal_matter).count() == 0
    assert MatterWorkVictory.objects.filter(matter=normal_matter).count() == 0


#: The UI-accessible routes outside `LISA TEEMALE` that create one of the
#: records this rule is about. They are separate doors onto the same file, and
#: a stale page posting to one of them is the same defect wearing another URL.
STALE_OTHER_ROUTE_WRITES = [
    (
        "intelligence:add_important_date",
        {"matter_id": None},
        {"title": "Hiline tähtaeg", "precision": "YEAR", "year": "2030"},
        lambda m: m.important_dates.count(),
    ),
    (
        "intelligence:add_effective_date",
        {"matter_id": None},
        {"kind": "KNOWN_DATE", "precision": "YEAR", "year": "2030"},
        lambda m: m.effective_dates.count(),
    ),
    (
        "intelligence:add_work_victory",
        {"matter_id": None},
        {"title": "Hiline töövõit", "precision": "YEAR", "year": "2030"},
        lambda m: m.work_victories.count(),
    ),
]


@pytest.mark.parametrize(
    ("route", "kwargs", "payload", "probe"),
    STALE_OTHER_ROUTE_WRITES,
    ids=[row[0] for row in STALE_OTHER_ROUTE_WRITES],
)
def test_the_other_fact_routes_refuse_a_closed_matter_too(
    signed_in, specialist, normal_matter, route, kwargs, payload, probe
):
    """The workspace is not the only door onto these records.

    `Muuda teemat`'s own date and victory routes and the overview's `Kaasamine`
    form each write one of them directly, and a page rendered before a closure
    can post to any of them.
    """
    _close_elsewhere(normal_matter, specialist)
    address = dict.fromkeys(kwargs, normal_matter.pk)

    signed_in.post(reverse(route, kwargs=address), payload)

    assert probe(normal_matter) == 0


# ---------------------------------------------------------------------------
# The attachment's glyph is a document, not a control (2026-09-13)
# ---------------------------------------------------------------------------


def _app_css() -> str:
    from pathlib import Path

    from django.conf import settings

    return (Path(settings.BASE_DIR) / "static" / "css" / "app.css").read_text(encoding="utf-8")


def _file_glyph_rule() -> str:
    """The `.uxtl__file::before` declarations, comments stripped."""
    css = re.sub(r"/\*.*?\*/", " ", _app_css(), flags=re.S)
    at = css.index("#teema-vaade-wrap .uxtl__file::before")
    return css[at : css.index("}", at)]


def test_the_attachment_is_still_a_plain_link_on_its_filename(signed_in, normal_matter, specialist):
    """The glyph is drawn by the link, not wrapped around it.

    The filename is the whole clickable thing it always was: same anchor, same
    class, same `href` to the exact bytes, and no chip or button around it.
    """
    _post(
        signed_in,
        "matters:add_work_victory",
        normal_matter,
        _victory(),
        files=[_pdf("toend.pdf")],
    )

    body = _detail(signed_in, normal_matter)
    chronology = body[body.index('id="ajalugu-loend"') :]

    # A PDF also says it opens in a new tab (app/documents/inline.py).
    anchor = re.search(
        r'<a class="uxtl__file" href="([^"]+)" target="_blank" rel="noopener noreferrer">'
        r'toend\.pdf<span\s+class="uxtl__filedetail"> · PDF · [^<]+</span>'
        r'<span class="visually-hidden"> — avaneb uues aknas</span></a>',
        chronology,
    )
    assert anchor, "the attachment is no longer a bare `a.uxtl__file` around its filename"
    assert anchor.group(1).startswith("/"), "the link stopped pointing at the stored bytes"


def test_the_file_glyph_is_a_document_rather_than_an_empty_box():
    """It read as an unchecked checkbox, which is a promise it cannot keep.

    A 9×11 outline with a 1px border beside a filename offers to be ticked, and
    nothing here is interactive. What replaced it is the same 9×11 box filled
    and cut at the top-right corner — a page with its corner turned down.
    """
    rule = _file_glyph_rule()

    assert "border" not in rule, "the empty bordered box is back beside the filename"
    assert "clip-path" in rule, "the glyph no longer draws the folded corner"
    assert "background: currentColor" in rule, "the glyph stopped following the link's colour"
    # Same footprint, so the filename did not move to gain an icon.
    assert "width: 9px" in rule
    assert "height: 11px" in rule

"""Haldus → Ootab otsust: prepared suggestions answered in one place (docs/adr/0283).

KO, 27.12.2026: open to everyone in the department, reached from Haldus only. An answer here
goes through the same service as one on the Teema; a flagged or unclear row is answered alone,
in the request too; nothing somebody else answered or changed meanwhile is overwritten;
«Võta tagasi» puts back what was there; «Muuda» leaves the row waiting.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.ai_helpers import ledger as ledger_service
from app.ai_helpers import outcomes, outcomes_teema, switches, valdkond
from app.ai_helpers.enums import (
    Helper,
    Outcome,
    ProposalAction,
    ProposalStage,
    ProposalStatus,
    SuggestionAction,
    Verdict,
)
from app.ai_helpers.models import (
    KodaProposal,
    ProposalChange,
    ProposalOutcome,
    SuggestionChange,
    SurveyMatch,
    UnsureMark,
    ValdkondProposal,
)
from app.core.errors import DomainError
from app.haldus import waiting
from app.intelligence.models import MatterWorkVictory
from app.matters.enums import EngagementKind
from app.matters.models import MatterEngagement
from app.organisations.models import OrganisationType
from app.reporting import classification
from app.reporting.models import ClassificationSuggestion, SuggestionStatus
from app.taxonomy.models import PolicyArea
from app.workflow.enums import Track
from tests import factories

pytestmark = pytest.mark.django_db

HTMX = {"HTTP_HX_REQUEST": "true"}


def _on(*helpers: str) -> None:
    for helper in helpers:
        switches.update(helper, enabled=True, matters=[], owners=[], batch_size=20, actor=None)


@pytest.fixture(autouse=True)
def _helpers_on(db):
    _on(Helper.OUTCOMES, Helper.VALDKOND, Helper.SURVEY_MATCH)


@pytest.fixture
def opinion(specialist):
    matter = factories.MatterFactory(owner=specialist, title="Pakendiaruandluse muutmine")
    return factories.send_opinion_through_services(matter, specialist)


def _proposal(opinion: Any, text: str, *places: tuple[str, str, str], **extra: Any) -> KodaProposal:
    """A proposal with one place per (stage, outcome, quote)."""
    position = KodaProposal.objects.filter(submission=opinion).count() + 1
    row = KodaProposal.objects.create(
        submission=opinion,
        matter=opinion.matter,
        position=position,
        text=text,
        provision=f"§ {position}",
        quote=text,
        **extra,
    )
    for stage, outcome, quote in places:
        ProposalOutcome.objects.create(
            proposal=row,
            stage=stage,
            outcome=outcome,
            evidence_level="ALIGNMENT",
            quote=quote,
            explanation="Mudeli selgitus.",
            source_url="https://www.riigiteataja.ee/akt/1",
        )
    return row


def _yes(opinion: Any, text: str = "Pikendada tähtaega", **extra: Any) -> KodaProposal:
    place = (ProposalStage.ADOPTED, Outcome.REFLECTED, f"{text} säte")
    return _proposal(opinion, text, place, **extra)


def _kind(key: str) -> waiting.Kind:
    return next(kind for kind in waiting.KINDS if kind.key == key)


def _token(user: Any, key: str, item: Any) -> str:
    row = _kind(key).find(user, item.pk)
    assert row is not None
    return row.token


def _press(client: Any, user: Any, key: str, item: Any, action: str, **post: Any) -> Any:
    if "nahtud" not in post:
        post["nahtud"] = _token(user, key, item)
    return client.post(
        reverse("haldus:waiting_row", kwargs={"kind": key, "pk": item.pk}),
        {"otsus": action, **post},
        **HTMX,
    )


def _list(client: Any, **query: str) -> str:
    answer = client.get(reverse("haldus:waiting"), query)
    assert answer.status_code == 200
    return answer.content.decode()


# -- who, and where ------------------------------------------------------------------------


def test_everyone_in_the_department_reads_it_and_only_writers_answer(client, reader, opinion):
    row = _yes(opinion)
    client.force_login(reader)
    page = _list(client)
    assert row.text in page
    assert "Kinnita valitud" not in page and "Pole kindel</button>" not in page
    assert _press(client, reader, "tulemus", row, "YES").status_code == 404
    url = reverse("haldus:waiting_confirm", kwargs={"kind": "tulemus"})
    assert client.post(url, {"rida": f"{row.pk}:x"}).status_code == 404
    row.refresh_from_db()
    assert row.verdict == ""


def test_an_account_without_business_content_gets_nothing(client, administrator, opinion):
    _yes(opinion)
    client.force_login(administrator)
    assert client.get(reverse("haldus:waiting")).status_code == 404


def test_only_haldus_links_to_it(signed_in, normal_matter):
    url = reverse("haldus:waiting")
    assert url in signed_in.get(reverse("haldus:index")).content.decode()
    for page in (
        reverse("matters:my_work"),
        reverse("matters:matter_detail", kwargs={"pk": normal_matter.pk}),
    ):
        assert url not in signed_in.get(page, follow=True).content.decode()


def test_a_kind_whose_helper_is_off_is_left_out(signed_in, opinion):
    _yes(opinion)
    switches.update(
        Helper.OUTCOMES, enabled=False, matters=[], owners=[], batch_size=20, actor=None
    )
    page = _list(signed_in, liik="tulemus")
    assert "Koja ettepanekud" not in page and ">Saatja" in page


def test_a_simulated_row_is_never_shown_in_production(signed_in, opinion, settings):
    row = _yes(opinion, mocked=True)
    assert row.text in _list(signed_in)
    settings.APPLICATION_ENVIRONMENT = "production"
    assert row.text not in _list(signed_in)


def test_no_suggestions_is_one_line(signed_in):
    assert "Ettepanekuid ei ole." in _list(signed_in)


# -- koda's proposals ----------------------------------------------------------------------


def test_an_answer_is_the_teemas_own_answer(signed_in, specialist, opinion):
    row = _yes(opinion)
    answer = _press(signed_in, specialist, "tulemus", row, "YES")
    said = answer.content.decode()
    assert "Võta tagasi" in said and specialist.display_name in said
    assert 'id="dec-total" hx-swap-oob="true">0<' in said
    row.refresh_from_db()
    assert (row.verdict, row.marked_by) == (Verdict.YES, specialist)
    place = row.outcomes.get()
    assert row.chosen_outcome == place and place.status == ProposalStatus.ACCEPTED
    assert ProposalChange.objects.filter(proposal=row, action=ProposalAction.MARK).count() == 1


def test_take_back_puts_the_suggestion_back_as_it_was(signed_in, specialist, opinion):
    row = _yes(opinion)
    before = _token(specialist, "tulemus", row)
    _press(signed_in, specialist, "tulemus", row, "PARTLY")
    _press(signed_in, specialist, "tulemus", row, "YES", nahtud=before)  # refused: answered
    row.refresh_from_db()
    assert row.verdict == Verdict.PARTLY
    _press(signed_in, specialist, "tulemus", row, "tagasi")
    row.refresh_from_db()
    assert (row.verdict, row.marked_by, row.marked_at, row.chosen_outcome) == ("", None, None, None)
    place = row.outcomes.get()
    assert (place.status, place.decided_by) == (ProposalStatus.PENDING, None)
    assert _token(specialist, "tulemus", row) == before
    assert row.changes.filter(action=ProposalAction.UNMARK, actor=specialist).exists()


def test_take_back_keeps_a_source_chosen_before_the_answer(specialist, opinion):
    row = _yes(opinion)
    place = row.outcomes.get()
    ledger_service.choose_source(place, actor=specialist, proposal=row)
    ledger_service.mark(row, actor=specialist, verdict="YES", note="")
    ledger_service.unmark(row, actor=specialist)
    row.refresh_from_db()
    place.refresh_from_db()
    assert row.chosen_outcome == place and place.status == ProposalStatus.ACCEPTED


def test_an_answer_never_lands_on_a_row_that_changed(signed_in, specialist, opinion):
    row = _yes(opinion)
    seen = _token(specialist, "tulemus", row)
    ledger_service.edit(row, actor=specialist, text="Teine sõnastus")
    answer = _press(signed_in, specialist, "tulemus", row, "YES", nahtud=seen)
    said = answer.content.decode()
    assert waiting.CHANGED in said and "Teine sõnastus" in said
    row.refresh_from_db()
    assert row.verdict == ""


def test_edit_leaves_the_row_waiting_and_keeps_the_models_words(signed_in, specialist, opinion):
    row = _yes(opinion)
    place = row.outcomes.get()
    form = signed_in.get(
        reverse("haldus:waiting_row", kwargs={"kind": "tulemus", "pk": row.pk}), {"muuda": "1"}
    ).content.decode()
    assert "Mudeli selgitus." in form and "Salvesta" in form
    answer = _press(
        signed_in,
        specialist,
        "tulemus",
        row,
        "salvesta",
        tekst="Parandatud ettepanek",
        markus="Juristi märkus",
        **{f"selgitus-{place.pk}": "Juristi selgitus"},
    )
    said = answer.content.decode()
    assert "Muudetud, ootab otsust" in said and "Kas arvestati?" in said
    assert '<span class="ledger__label">Selgitus:</span> Juristi selgitus' in said
    row.refresh_from_db()
    place.refresh_from_db()
    assert (row.text, row.proposed_text) == ("Parandatud ettepanek", "Pikendada tähtaega")
    assert (row.note, row.verdict) == ("Juristi märkus", "")
    assert (place.explanation, place.proposed_explanation) == (
        "Juristi selgitus",
        "Mudeli selgitus.",
    )
    assert row.changes.filter(action=ProposalAction.EDIT, actor=specialist).count() == 3
    _press(signed_in, specialist, "tulemus", row, "YES")
    row.refresh_from_db()
    assert (row.verdict, row.note) == (Verdict.YES, "Juristi märkus")


def test_an_old_long_wording_does_not_stop_another_edit(signed_in, specialist, opinion):
    row = _yes(opinion, text="Pikk " * 90)
    _press(signed_in, specialist, "tulemus", row, "salvesta", tekst=row.text, markus="Märge")
    row.refresh_from_db()
    assert row.note == "Märge" and row.proposed_text == ""


def test_a_later_reading_spares_an_edited_explanation(specialist, opinion):
    from tests.test_teema_ai_outcomes import _stages

    row = _proposal(opinion, "Pikendada tähtaega 30 päevani")
    _stages(row)
    place = row.outcomes.filter(current=True, stage=ProposalStage.SUBMITTED).get()
    ledger_service.edit_explanation(place, actor=specialist, proposal=row, text="Juristi sõnad")
    _stages(row)
    kept = row.outcomes.filter(current=True, stage=ProposalStage.SUBMITTED).get()
    assert kept.pk == place.pk and kept.explanation == "Juristi sõnad"


def test_several_sources_have_no_tick_and_the_chosen_one_is_the_proof(
    signed_in, specialist, opinion
):
    row = _proposal(
        opinion,
        "Vähendada tasu",
        (ProposalStage.SUBMITTED, Outcome.NOT_REFLECTED, "Tasu on 120 eurot."),
        (ProposalStage.ADOPTED, Outcome.PARTIAL, "Tasu on 90 eurot."),
    )
    drawn = _kind("tulemus").find(specialist, row.pk)
    assert drawn is not None and drawn.several and drawn.suggest == "" and not drawn.tickable
    page = _list(signed_in, pakub="ei-selgu")
    assert row.text in page and "data-dec-pick" not in page
    assert row.text not in _list(signed_in, pakub="PARTLY")
    adopted = row.outcomes.get(stage=ProposalStage.ADOPTED)
    _press(signed_in, specialist, "tulemus", row, "PARTLY", allikas=str(adopted.pk))
    row.refresh_from_db()
    assert (row.verdict, row.chosen_outcome) == (Verdict.PARTLY, adopted)


def test_one_passage_read_two_ways_shows_both_places(signed_in, specialist, opinion):
    same = "Aruanne esitatakse kord aastas."
    row = _proposal(
        opinion,
        "Esitada aruanne kord aastas",
        (ProposalStage.MINISTRY, Outcome.REFLECTED, same),
        (ProposalStage.SUBMITTED, Outcome.REFLECTED, same),
        (ProposalStage.ADOPTED, Outcome.NOT_REFLECTED, same),
    )
    drawn = _kind("tulemus").find(specialist, row.pk)
    assert drawn is not None and drawn.several and drawn.suggest == ""
    assert [place.label for place in drawn.places] == [
        "Ministeeriumi vastus",
        "Vastuvõetud õigusakt",
    ]
    assert _list(signed_in).count('name="allikas"') == 2
    adopted = row.outcomes.get(stage=ProposalStage.ADOPTED)
    _press(signed_in, specialist, "tulemus", row, "NO", allikas=str(adopted.pk))
    row.refresh_from_db()
    assert (row.verdict, row.chosen_outcome) == (Verdict.NO, adopted)


def test_the_filter_and_the_row_read_the_same_places(signed_in, specialist, opinion):
    """A source chosen before the answer stays a place after a later reading replaced it."""
    row = _yes(opinion)
    chosen = row.outcomes.get()
    ledger_service.choose_source(chosen, actor=specialist, proposal=row)
    ProposalOutcome.objects.filter(pk=chosen.pk).update(current=False)
    ProposalOutcome.objects.create(
        proposal=row,
        stage=ProposalStage.ADOPTED,
        outcome=Outcome.NOT_REFLECTED,
        evidence_level="ALIGNMENT",
        quote="Uus lugemine",
    )
    drawn = _kind("tulemus").find(specialist, row.pk)
    assert drawn is not None and drawn.suggest == ""
    for wanted in ("YES", "NO"):
        assert row.text not in _list(signed_in, pakub=wanted)
    assert row.text in _list(signed_in, pakub="ei-selgu")


def test_an_answer_a_work_victory_rests_on_is_not_taken_back(signed_in, specialist, opinion):
    row = _yes(opinion)
    _press(signed_in, specialist, "tulemus", row, "YES")
    place = row.outcomes.get()
    outcomes_teema.decide_outcome(specialist, row.matter, str(place.pk), "toovoit", {})
    victory = MatterWorkVictory.objects.get()
    said = _press(signed_in, specialist, "tulemus", row, "tagasi").content.decode()
    row.refresh_from_db()
    assert ledger_service.HAS_VICTORY in said and row.verdict == Verdict.YES
    assert MatterWorkVictory.objects.filter(pk=victory.pk).exists()
    MatterWorkVictory.objects.filter(pk=victory.pk).update(removed_at=timezone.now())
    _press(signed_in, specialist, "tulemus", row, "tagasi")
    row.refresh_from_db()
    assert row.verdict == ""


def test_a_source_of_another_proposal_is_refused(signed_in, specialist, opinion):
    row, other = _yes(opinion), _yes(opinion, "Teine ettepanek")
    _press(signed_in, specialist, "tulemus", row, "YES", allikas=str(other.outcomes.get().pk))
    row.refresh_from_db()
    assert row.verdict == ""


def test_the_places_of_a_merged_proposal_count_as_its_own(specialist, opinion):
    keep = _proposal(opinion, "Alles")
    gone = _yes(opinion, "Ühendatud")
    gone.status, gone.merged_into = ProposalStatus.DISMISSED, keep
    gone.save()
    rows = _kind("tulemus").listed(specialist, waiting.OPEN)
    assert [row.pk for row in rows] == [keep.pk]
    drawn = _kind("tulemus").find(specialist, keep.pk)
    assert drawn is not None and drawn.suggest == Verdict.YES


# -- many at once --------------------------------------------------------------------------


def _confirm(client: Any, user: Any, key: str, *items: Any, **tokens: str) -> Any:
    rows = [f"{item.pk}:{_token(user, key, item)}" for item in items]
    return client.post(
        reverse("haldus:waiting_confirm", kwargs={"kind": key}),
        {"rida": [*rows, *tokens.values()]},
        **HTMX,
    )


def test_ticked_rows_are_answered_as_suggested_each_with_its_own_history(
    signed_in, specialist, opinion
):
    yes = _yes(opinion)
    no = _proposal(
        opinion, "Jätta välja", (ProposalStage.ADOPTED, Outcome.NOT_REFLECTED, "Kohustus jäi.")
    )
    answer = _confirm(signed_in, specialist, "tulemus", yes, no)
    assert "Kinnitatud: 2." in answer.content.decode()
    for row, verdict in ((yes, Verdict.YES), (no, Verdict.NO)):
        row.refresh_from_db()
        assert row.verdict == verdict
        change = row.changes.get(action=ProposalAction.MARK)
        assert change.actor == specialist


def test_a_flagged_row_is_refused_in_the_request_itself(signed_in, specialist, opinion):
    clear, flagged = _yes(opinion), _yes(opinion, "Kahtlane ettepanek")
    assert ledger_service.flag({str(flagged.pk): Verdict.PARTLY}) == 1
    page = _list(signed_in)
    assert "Vaata üle" in page and "Teine lugemine: Osaliselt" in page
    assert page.count("data-dec-pick") == 1
    said = _confirm(signed_in, specialist, "tulemus", clear, flagged).content.decode()
    assert "Kinnitatud: 1. Vahele jäi: 1." in said and waiting.ONE_BY_ONE in said
    flagged.refresh_from_db()
    assert flagged.verdict == ""
    _press(signed_in, specialist, "tulemus", flagged, "PARTLY")
    flagged.refresh_from_db()
    assert flagged.verdict == Verdict.PARTLY


def test_a_row_answered_meanwhile_is_skipped_and_named(
    signed_in, specialist, other_specialist, opinion
):
    mine, theirs = _yes(opinion), _yes(opinion, "Teise oma")
    stale = f"{theirs.pk}:{_token(specialist, 'tulemus', theirs)}"
    ledger_service.mark(theirs, actor=other_specialist, verdict="NO", note="")
    said = _confirm(signed_in, specialist, "tulemus", mine, vana=stale).content.decode()
    assert "Vahele jäi: 1." in said
    assert waiting.ANSWERED in said and other_specialist.display_name in said
    theirs.refresh_from_db()
    assert (theirs.verdict, theirs.marked_by) == (Verdict.NO, other_specialist)


def test_no_more_than_one_page_is_taken_at_once(signed_in, opinion):
    rows = [f"{_yes(opinion, f'Ettepanek {n}').pk}:x" for n in range(26)]
    url = reverse("haldus:waiting_confirm", kwargs={"kind": "tulemus"})
    assert signed_in.post(url, {"rida": rows}).status_code == 404
    assert not KodaProposal.objects.exclude(verdict="").exists()


# -- «Pole kindel» -------------------------------------------------------------------------


def test_not_sure_moves_the_row_to_its_own_filter_and_answers_nothing(
    signed_in, specialist, opinion
):
    row = _yes(opinion)
    said = _press(signed_in, specialist, "tulemus", row, "pole-kindel").content.decode()
    assert "Võta tagasi" in said and 'id="dec-total" hx-swap-oob="true">0<' in said
    row.refresh_from_db()
    assert row.verdict == ""
    assert row.text not in _list(signed_in)
    parked = _list(signed_in, olek="pole-kindel")
    assert row.text in parked and "Kas arvestati?" in parked and "data-dec-pick" not in parked
    token = f"{row.pk}:{_token(specialist, 'tulemus', row)}"
    assert (
        "Vahele jäi: 1." in _confirm(signed_in, specialist, "tulemus", rida=token).content.decode()
    )
    _press(signed_in, specialist, "tulemus", row, "tagasi")
    assert row.text in _list(signed_in)


def test_an_answer_on_the_teema_ends_the_doubt(signed_in, specialist, opinion):
    row = _yes(opinion)
    _press(signed_in, specialist, "tulemus", row, "pole-kindel")
    signed_in.post(
        reverse(
            "matters:matter_ai_decide_key",
            kwargs={"pk": row.matter_id, "helper": "ettepanek"},
        ),
        {"leid": str(row.pk), "otsus": "margi", "hinnang": "YES"},
    )
    row.refresh_from_db()
    assert row.verdict == Verdict.YES and not UnsureMark.objects.exists()


# -- the other three kinds -----------------------------------------------------------------


@pytest.fixture
def areas(specialist):
    matter = factories.MatterFactory(owner=specialist, title="Käibemaks", track="")
    return ValdkondProposal.objects.create(
        matter=matter,
        policy_area_keys=["maksud-ja-toll"],
        track=Track.DOMESTIC,
        confidence="h",
        reason="Pealkiri nimetab käibemaksu.",
    )


@pytest.fixture
def sender(specialist):
    ministry = factories.OrganisationFactory(
        name="Rahandusministeerium", organisation_type=OrganisationType.MINISTRY
    )
    return ClassificationSuggestion.objects.create(
        matter=factories.MatterFactory(owner=specialist, title="Maksukorraldus"),
        policy_area_keys=["maksud-ja-toll"],
        sender=ministry,
        confidence="h",
        source="test",
    )


@pytest.fixture
def survey(specialist):
    held = MatterEngagement.objects.create(
        matter=factories.MatterFactory(owner=specialist, title="Riigihanked"),
        kind=EngagementKind.OTHER,
        title="Hangete kaasamine",
        alchemer_url="",
        occurred_on=dt.date(2026, 2, 3),
    )
    return SurveyMatch.objects.create(
        host="kysitlus.koda.ee",
        survey_id=907,
        title="Riigihanked 2026",
        starts_on=dt.date(2026, 2, 4),
        ends_on=dt.date(2026, 2, 17),
        engagement=held,
        reason="Kuupäevad langevad kokku.",
        confidence="h",
    )


def _filed(matter: Any) -> tuple[list[str], str]:
    matter.refresh_from_db()
    return sorted(matter.policy_areas.values_list("key", flat=True)), matter.track


def test_valdkond_is_edited_confirmed_and_taken_back(signed_in, specialist, sender):
    """The sender beside it is neither written nor lost."""
    ministry = sender.sender
    refused = _press(signed_in, specialist, "valdkond", sender, "salvesta", valdkond=[""])
    assert "Vali valdkond." in refused.content.decode()
    _press(signed_in, specialist, "valdkond", sender, "salvesta", valdkond=["energeetika", ""])
    sender.refresh_from_db()
    assert (sender.policy_area_keys, sender.status) == (["energeetika"], SuggestionStatus.PENDING)
    assert "Muudetud, ootab otsust" in _list(signed_in, liik="valdkond")
    _press(signed_in, specialist, "valdkond", sender, "jah")
    assert _filed(sender.matter)[0] == ["energeetika"]
    assert not sender.matter.source_organisations.exists()
    _press(signed_in, specialist, "valdkond", sender, "tagasi")
    sender.refresh_from_db()
    assert sender.status == SuggestionStatus.PENDING and _filed(sender.matter)[0] == []
    assert sender.sender == ministry
    actions = SuggestionChange.objects.filter(item=sender.pk).values_list("action", flat=True)
    assert list(actions) == [SuggestionAction.EDIT, SuggestionAction.ACCEPT, SuggestionAction.UNDO]


def test_take_back_never_removes_what_somebody_chose_since(signed_in, specialist, sender):
    _press(signed_in, specialist, "valdkond", sender, "jah")
    sender.matter.policy_areas.add(PolicyArea.objects.get(key="energeetika"))
    said = _press(signed_in, specialist, "valdkond", sender, "tagasi").content.decode()
    assert "Teemat on vahepeal muudetud" in said
    assert _filed(sender.matter)[0] == ["energeetika", "maksud-ja-toll"]


def _propose(item, keys):
    classification.propose(item.matter, keys=keys, reason="AI ütles nii.", confidence="m")
    item.refresh_from_db()


def test_two_different_suggestions_are_one_row_and_the_person_picks(signed_in, specialist, sender):
    _propose(sender, ["energeetika"])
    (row,) = _kind("valdkond").rows(
        specialist, list(_kind("valdkond").listed(specialist, waiting.OPEN))
    )
    assert row.several and not row.tickable
    page = _list(signed_in, liik="valdkond")
    assert "Pealkirja järgi" in page and "AI abiline" in page and "data-dec-group" not in page
    said = _press(signed_in, specialist, "valdkond", sender, "jah").content.decode()
    assert "Vali valdkond." in said and _filed(sender.matter)[0] == []
    _press(signed_in, specialist, "valdkond", sender, "jah", allikas="ai")
    assert _filed(sender.matter)[0] == ["energeetika"]
    _press(signed_in, specialist, "valdkond", sender, "tagasi")
    _press(signed_in, specialist, "valdkond", sender, "jah", allikas="pealkiri")
    assert _filed(sender.matter)[0] == ["maksud-ja-toll"]


def test_changing_a_row_with_two_suggestions_leaves_one(signed_in, specialist, sender):
    _propose(sender, ["energeetika"])
    _press(signed_in, specialist, "valdkond", sender, "salvesta", valdkond=["maksud-ja-toll"])
    row = _kind("valdkond").find(specialist, sender.pk)
    assert row.tickable and row.changed


def test_the_same_areas_twice_are_one_suggestion(specialist, sender):
    _propose(sender, ["maksud-ja-toll"])
    row = _kind("valdkond").find(specialist, sender.pk)
    assert row.tickable and row.explanation == "AI ütles nii."


def test_the_helper_asks_a_teema_the_title_review_never_named(specialist, areas):
    classification.propose(areas.matter, keys=["energeetika"], reason="", confidence="l")
    (item,) = _kind("valdkond").waiting(specialist)
    assert item.matter == areas.matter and item.policy_area_keys == ["energeetika"]


def test_an_answered_teema_is_asked_again_only_about_other_areas(signed_in, specialist, sender):
    _press(signed_in, specialist, "valdkond", sender, "ei")
    _propose(sender, ["maksud-ja-toll"])
    assert sender.status == SuggestionStatus.DISMISSED
    _propose(sender, ["energeetika"])
    assert sender.status == SuggestionStatus.PENDING and sender.decided_by is None
    kept = SuggestionChange.objects.filter(item=sender.pk).last()
    assert kept.before["status"] == "DISMISSED" and kept.before["areas"] == ["maksud-ja-toll"]
    _press(signed_in, specialist, "valdkond", sender, "jah")
    _propose(sender, ["maksud-ja-toll"])
    assert sender.status == SuggestionStatus.ACCEPTED


def test_menetlusliik_leaves_the_valdkond_question_waiting(signed_in, specialist, areas):
    classification.propose(areas.matter, keys=areas.policy_area_keys, reason="", confidence="h")
    question = areas.matter.classification_suggestion
    form = {"menetlusliik": Track.STRATEGY}
    _press(signed_in, specialist, "menetlusliik", areas, "salvesta", **form)
    page = _list(signed_in, liik="menetlusliik")
    assert "Maksud" not in page
    _press(signed_in, specialist, "menetlusliik", areas, "jah")
    assert _filed(areas.matter) == ([], Track.STRATEGY)
    assert list(_kind("valdkond").waiting(specialist)) == [question]
    _press(signed_in, specialist, "menetlusliik", areas, "tagasi")
    assert _filed(areas.matter) == ([], "")
    _press(signed_in, specialist, "menetlusliik", areas, "ei")
    assert list(_kind("valdkond").waiting(specialist)) == [question]


def test_valdkond_leaves_the_menetlusliik_waiting_and_is_not_asked_on_the_teema(
    signed_in, specialist, areas
):
    classification.propose(areas.matter, keys=areas.policy_area_keys, reason="", confidence="h")
    question = areas.matter.classification_suggestion
    _press(signed_in, specialist, "valdkond", question, "ei")
    assert list(_kind("menetlusliik").waiting(specialist)) == [areas]
    (shown,) = valdkond.waiting(ValdkondProposal.objects.all())
    assert valdkond.row_for(shown, {})["areas"] == []
    valdkond.accept(shown, actor=specialist)
    assert _filed(areas.matter) == ([], Track.DOMESTIC)


def test_refusing_the_proposal_on_the_teema_refuses_its_areas_here(specialist, areas, sender):
    classification.propose(areas.matter, keys=areas.policy_area_keys, reason="", confidence="h")
    valdkond.dismiss(areas, actor=specialist)
    assert areas.matter not in [q.matter for q in _kind("valdkond").waiting(specialist)]
    # Beside the title review's own suggestion only the helper's half goes.
    _propose(sender, ["energeetika"])
    classification.refuse(sender.matter_id, ["energeetika"], actor=specialist)
    assert _kind("valdkond").find(specialist, sender.pk).tickable


@pytest.fixture
def named(areas):
    """A proposal that names a sender beside its Menetlusliik."""
    areas.sender = factories.OrganisationFactory(name="Pakutud saatja")
    areas.save()
    return areas


def _senders(item: Any) -> list[str]:
    return [org.name for org in item.matter.source_organisations.all()]


@pytest.mark.parametrize("first", ["jah", "ei"])
def test_menetlusliik_and_saatja_are_answered_apart(signed_in, specialist, named, first):
    """Either answer about one leaves the other as it was, and is taken back alone."""
    assert "Pakutud saatja" not in _list(signed_in, liik="menetlusliik")
    _press(signed_in, specialist, "menetlusliik", named, first)
    track = Track.DOMESTIC if first == "jah" else ""
    assert _filed(named.matter) == ([], track) and _senders(named) == []
    assert list(_kind("saatja").waiting(specialist)) == [named]
    _press(signed_in, specialist, "saatja", named, "jah")
    assert _filed(named.matter) == ([], track) and _senders(named) == ["Pakutud saatja"]
    _press(signed_in, specialist, "menetlusliik", named, "tagasi")
    assert _filed(named.matter) == ([], "") and _senders(named) == ["Pakutud saatja"]
    assert list(_kind("menetlusliik").waiting(specialist)) == [named]
    _press(signed_in, specialist, "saatja", named, "tagasi")
    assert _senders(named) == [] and list(_kind("saatja").waiting(specialist)) == [named]


def test_a_refused_saatja_leaves_the_menetlusliik_waiting(signed_in, specialist, named):
    _press(signed_in, specialist, "saatja", named, "ei")
    assert not _kind("saatja").waiting(specialist).exists() and _senders(named) == []
    assert list(_kind("menetlusliik").waiting(specialist)) == [named]
    page = _list(signed_in, liik="saatja", olek="otsustatud")
    assert "Käibemaks" in page and 'value="tagasi"' in page
    assert "Käibemaks" not in _list(signed_in, liik="menetlusliik", olek="otsustatud")


def test_a_wrong_saatja_is_changed_before_the_answer(signed_in, specialist, named):
    ministry = factories.OrganisationFactory(name="Ministeerium", organisation_type="MINISTRY")
    said = _press(signed_in, specialist, "saatja", named, "salvesta", saatja="")
    assert "Vali saatja." in said.content.decode()
    _press(signed_in, specialist, "saatja", named, "salvesta", saatja=str(ministry.pk))
    page = _list(signed_in, liik="saatja")
    assert "Ministeerium" in page and "Muudetud, ootab otsust" in page
    _press(signed_in, specialist, "saatja", named, "jah")
    assert _senders(named) == ["Ministeerium"]


def test_one_saatja_is_confirmed_on_many_teemad(signed_in, specialist, named):
    other = ValdkondProposal.objects.create(
        matter=factories.MatterFactory(owner=specialist, track=""),
        track=Track.STRATEGY,
        sender=named.sender,
        confidence="m",
    )
    picked = [f"{row.pk}:{_token(specialist, 'saatja', row)}" for row in (named, other)]
    url = reverse("haldus:waiting_confirm", kwargs={"kind": "saatja"})
    assert "Kinnitatud: 2." in signed_in.post(url, {"rida": picked}, **HTMX).content.decode()
    assert _senders(named) == _senders(other) == ["Pakutud saatja"]
    assert _kind("menetlusliik").waiting(specialist).count() == 2


def test_not_sure_about_the_saatja_says_nothing_about_the_menetlusliik(
    signed_in, specialist, named
):
    _press(signed_in, specialist, "saatja", named, "pole-kindel")
    assert not _kind("saatja").listed(specialist, waiting.OPEN).exists()
    assert list(_kind("menetlusliik").listed(specialist, waiting.OPEN)) == [named]


def test_a_sender_the_teema_has_is_neither_asked_nor_replaced(signed_in, specialist, named):
    seen = _token(specialist, "saatja", named)
    ours = factories.OrganisationFactory(name="Oma saatja")
    named.matter.source_organisations.add(ours)
    assert not _kind("saatja").waiting(specialist).exists()
    said = _press(signed_in, specialist, "saatja", named, "jah", nahtud=seen).content.decode()
    assert "See ettepanek ei oota enam otsust." in said
    assert _senders(named) == ["Oma saatja"]


def test_take_back_leaves_a_saatja_chosen_since(signed_in, specialist, named):
    _press(signed_in, specialist, "saatja", named, "jah")
    named.matter.source_organisations.add(factories.OrganisationFactory(name="Lisatud"))
    said = _press(signed_in, specialist, "saatja", named, "tagasi").content.decode()
    assert "Teemat on vahepeal muudetud" in said and len(_senders(named)) == 2


def test_a_joined_answer_from_before_is_taken_back_whole(signed_in, specialist, named):
    """Until 29.12.2026 «Jah» about the Menetlusliik wrote the sender with it."""
    _press(signed_in, specialist, "menetlusliik", named, "jah")
    named.matter.source_organisations.add(named.sender)
    change = SuggestionChange.objects.get(item=named.pk)
    change.after = {**change.after, "sender": str(named.sender_id)}
    change.save()
    _press(signed_in, specialist, "menetlusliik", named, "tagasi")
    assert _filed(named.matter) == ([], "") and _senders(named) == []


@pytest.mark.parametrize(("key", "name"), [("valdkond", "sender"), ("menetlusliik", "areas")])
def test_a_row_the_teema_no_longer_needs_says_so(signed_in, specialist, request, key, name):
    item = request.getfixturevalue(name)
    seen = _token(specialist, key, item)
    item.matter.policy_areas.add(PolicyArea.objects.get(key="energeetika"))
    item.matter.track = Track.DOMESTIC
    item.matter.save()
    said = _press(signed_in, specialist, key, item, "jah", nahtud=seen).content.decode()
    assert "See ettepanek ei oota enam otsust." in said


def test_a_whole_valdkond_is_confirmed_in_one_go(signed_in, specialist):
    rows = [
        ClassificationSuggestion.objects.create(
            matter=factories.MatterFactory(owner=specialist),
            policy_area_keys=["maksud-ja-toll"],
            confidence="h",
            source="test",
        )
        for _ in range(30)
    ]
    picked = [f"{row.pk}:{_token(specialist, 'valdkond', row)}" for row in rows]
    url = reverse("haldus:waiting_confirm", kwargs={"kind": "valdkond"})
    said = signed_in.post(url, {"rida": picked}, **HTMX).content.decode()
    assert "Kinnitatud: 30." in said
    assert not _kind("valdkond").waiting(specialist).exists()


def test_what_waited_before_the_two_lists_is_moved(specialist, areas, sender):
    """Migration ai_helpers/0018, on the rows as the earlier version left them."""
    import importlib

    from django.apps import apps

    both = ValdkondProposal.objects.create(
        matter=sender.matter,
        policy_area_keys=["energeetika"],
        track=Track.DOMESTIC,
        confidence="m",
        reason="AI",
    )
    refused = ClassificationSuggestion.objects.create(
        matter=factories.MatterFactory(owner=specialist, track=""),
        policy_area_keys=["maksud-ja-toll"],
        confidence="h",
        source="test",
    )
    classification.dismiss(refused, actor=specialist)
    ValdkondProposal.objects.create(
        matter=refused.matter, policy_area_keys=["energeetika"], confidence="m"
    )
    sender.matter.track = ""
    sender.matter.save()
    moved = importlib.import_module("app.ai_helpers.migrations.0018_areas_asked_once")
    for _ in range(2):  # a second run changes nothing
        moved.gather(apps, None)
        for row in (sender, both, refused):
            row.refresh_from_db()
        assert areas.matter.classification_suggestion.policy_area_keys == ["maksud-ja-toll"]
        assert sender.other_area_keys == ["energeetika"] and both.sender == sender.sender
        assert refused.status == "PENDING" and refused.policy_area_keys == ["energeetika"]
        assert SuggestionChange.objects.filter(item=refused.pk).count() == 2
        assert _kind("valdkond").waiting(specialist).count() == 3


def test_the_move_is_made_by_the_migration_itself(specialist, areas, sender):
    """`ai_helpers/0018` through the executor: back takes nothing away, forward asks once."""
    from tests.test_ai_helpers_switches import _migrate_switches_to

    ValdkondProposal.objects.create(
        matter=sender.matter, policy_area_keys=["energeetika"], confidence="m", reason="AI"
    )
    try:
        _migrate_switches_to(("ai_helpers", "0017_sender_beside_the_track"))
        assert ClassificationSuggestion.objects.count() == 1
    finally:
        _migrate_switches_to(("ai_helpers", "0018_areas_asked_once"))
    sender.refresh_from_db()
    assert sender.other_area_keys == ["energeetika"]
    assert areas.matter.classification_suggestion.policy_area_keys == ["maksud-ja-toll"]


def test_survey_link_is_filled_moved_and_taken_back(signed_in, specialist, survey):
    other = MatterEngagement.objects.create(
        matter=survey.engagement.matter,
        kind=EngagementKind.OTHER,
        title="Teine ring",
        occurred_on=dt.date(2026, 2, 10),
    )
    _press(signed_in, specialist, "kysimustik", survey, "salvesta", kaasamine=str(other.pk))
    _press(signed_in, specialist, "kysimustik", survey, "jah")
    other.refresh_from_db()
    assert "907" in other.alchemer_url
    _press(signed_in, specialist, "kysimustik", survey, "tagasi")
    other.refresh_from_db()
    survey.refresh_from_db()
    assert other.alchemer_url == "" and survey.status == ProposalStatus.PENDING


@pytest.mark.parametrize(
    ("key", "name"), [("menetlusliik", "areas"), ("valdkond", "sender"), ("kysimustik", "survey")]
)
def test_no_writes_nothing_and_can_be_taken_back(signed_in, specialist, request, key, name):
    item = request.getfixturevalue(name)
    before = _token(specialist, key, item)
    said = _press(signed_in, specialist, key, item, "ei").content.decode()
    assert "<b>Ei</b>" in said
    item.refresh_from_db()
    assert item.status == ProposalStatus.DISMISSED and item.decided_by == specialist
    assert 'value="tagasi"' in _list(signed_in, liik=key, olek="otsustatud")
    _press(signed_in, specialist, key, item, "tagasi")
    assert _token(specialist, key, item) == before


def test_an_acceptance_without_a_recorded_history_is_not_offered_back(signed_in, specialist, areas):
    _press(signed_in, specialist, "menetlusliik", areas, "jah")
    SuggestionChange.objects.all().delete()
    page = _list(signed_in, liik="menetlusliik", olek="otsustatud")
    assert "Käibemaks" in page and 'value="tagasi"' not in page


# -- the request itself --------------------------------------------------------------------


def test_the_filters_narrow_the_list(signed_in, specialist, other_specialist, opinion):
    _yes(opinion)
    year = str(opinion.sent_at.year)
    assert "Pikendada" in _list(signed_in, aasta=year, jurist=str(specialist.pk), pakub="YES")
    assert "Pikendada" not in _list(signed_in, aasta="2001")
    assert "Pikendada" not in _list(signed_in, jurist=str(other_specialist.pk))
    assert "Pikendada" not in _list(signed_in, pakub="NO")
    _list(signed_in, liik="x", olek="x", aasta="x", jurist="x", pakub="x", leht="x")


def test_a_filter_stays_on_offer_when_nothing_is_left_under_it(
    signed_in, other_specialist, opinion
):
    _yes(opinion)
    page = _list(signed_in, aasta="2001", jurist=str(other_specialist.pk))
    assert '<option value="2001" selected>2001</option>' in page
    assert f'<option value="{other_specialist.pk}" selected>' in page


def test_without_htmx_the_press_returns_to_the_same_list(signed_in, specialist, opinion):
    row = _yes(opinion)
    answer = signed_in.post(
        reverse("haldus:waiting_row", kwargs={"kind": "tulemus", "pk": row.pk}),
        {
            "otsus": "YES",
            "nahtud": _token(specialist, "tulemus", row),
            "tagasi_paring": "liik=tulemus&olek=pole-kindel&kuhu=//kuri.ee",
        },
    )
    assert answer.status_code == 302
    assert answer["Location"] == reverse("haldus:waiting") + "?liik=tulemus&olek=pole-kindel"


def test_unknown_kinds_rows_and_answers_are_refused(signed_in, specialist, opinion):
    row = _yes(opinion)
    for key, pk in (("tundmatu", row.pk), ("valdkond", row.pk)):
        url = reverse("haldus:waiting_row", kwargs={"kind": key, "pk": pk})
        assert signed_in.post(url, {"otsus": "YES"}).status_code == 404
    said = _press(signed_in, specialist, "tulemus", row, "jah").content.decode()
    assert waiting.UNKNOWN in said


def test_every_kind_offers_its_edit_form_and_every_answer_names_a_real_row(
    signed_in, specialist, opinion, named, sender, survey
):
    items = {
        "tulemus": _yes(opinion),
        "valdkond": sender,
        "menetlusliik": named,
        "saatja": named,
        "kysimustik": survey,
    }
    for key, item in items.items():
        page = _list(signed_in, liik=key)
        assert f'id="dec-{item.pk}"' in page and "data-dec-pick" in page
        url = reverse("haldus:waiting_row", kwargs={"kind": key, "pk": item.pk})
        assert "Loobu" in signed_in.get(url, {"muuda": "1"}).content.decode()
        assert "Loobu" not in signed_in.get(url).content.decode()


def test_the_page_costs_the_same_with_more_rows(signed_in, specialist, opinion):
    _yes(opinion)

    def cost() -> int:
        with CaptureQueriesContext(
            connection,
        ) as seen:
            _list(signed_in)
        return len(seen)

    cost()
    few = cost()
    for n in range(12):
        matter = factories.MatterFactory(owner=specialist)
        _yes(factories.send_opinion_through_services(matter, specialist), f"Ettepanek {n}")
    assert cost() <= few


def test_flags_are_loaded_from_a_file_and_only_on_waiting_rows(tmp_path, opinion, specialist):
    import json

    from django.core.management import CommandError, call_command

    one, two, done = _yes(opinion), _yes(opinion, "Teine"), _yes(opinion, "Vastatud")
    ledger_service.mark(done, actor=specialist, verdict="YES", note="")
    listed = tmp_path / "list.json"
    listed.write_text(
        json.dumps({str(one.pk): "PARTLY", str(two.pk): "", str(done.pk): "NO"}), "utf-8"
    )
    call_command("flag_proposals", str(listed), "--dry-run")
    assert not KodaProposal.objects.filter(look_again=True).exists()
    call_command("flag_proposals", str(listed))
    flagged = KodaProposal.objects.filter(look_again=True).values_list("pk", "second_reading")
    assert dict(flagged) == {one.pk: "PARTLY", two.pk: ""}
    listed.write_text(json.dumps({str(one.pk): "MAYBE"}), "utf-8")
    with pytest.raises((CommandError, DomainError)):
        call_command("flag_proposals", str(listed))


def test_statistics_follow_an_answer_taken_back(signed_in, specialist, opinion):
    row = _yes(opinion)
    _press(signed_in, specialist, "tulemus", row, "YES")
    assert outcomes.counted(ProposalOutcome.objects.filter(proposal=row)).exists()
    _press(signed_in, specialist, "tulemus", row, "tagasi")
    assert not outcomes.counted(ProposalOutcome.objects.filter(proposal=row)).exists()


def test_estonian_days_are_written_short():
    day = dt.date
    assert waiting._days(day(2026, 2, 3), day(2026, 2, 17)) == "3.–17.2.2026"
    assert waiting._days(day(2026, 1, 28), day(2026, 2, 5)) == "28.1.–5.2.2026"
    assert waiting._days(day(2025, 12, 28), day(2026, 1, 5)) == "28.12.2025–5.1.2026"
    assert waiting._days(day(2026, 2, 3), None) == "3.2.2026"
    assert re.fullmatch(r"1\xa0670", waiting.thousands(1670))


def test_the_next_page_starts_where_the_answered_rows_left_it(signed_in, specialist, opinion):
    rows = [_yes(opinion, text=f"Ettepanek number {n:02d}") for n in range(60)]
    seen = [row for row in rows if f"dec-{row.pk}" in _list(signed_in, liik="tulemus")]
    assert len(seen) == 25
    for row in seen[:10]:
        _press(signed_in, specialist, "tulemus", row, "YES")
    left = [row for row in rows if row not in seen]
    pages = [_list(signed_in, liik="tulemus", leht=str(n), nihe="10") for n in (2, 3)]
    assert [sum(f"dec-{row.pk}" in page for row in left) for page in pages] == [25, 10]
    assert "Leht 3 / 3" in pages[1] and "nihe=10&amp;leht=2" in pages[1]
    # A made-up number is no error, and the list's own first page is the first again.
    _list(signed_in, liik="tulemus", leht="9", nihe="999999999")
    first = _list(signed_in, liik="tulemus", nihe="10")
    assert sum(f"dec-{row.pk}" in first for row in seen[10:]) == 15


def test_a_refused_save_keeps_what_was_typed(signed_in, specialist, opinion):
    row = _yes(opinion)
    place = row.outcomes.get()
    typed = {
        "tekst": "Uus sõnastus",
        "markus": "Minu märkus",
        f"selgitus-{place.pk}": "Minu põhjus",
    }
    shown = _token(specialist, "tulemus", row)
    ledger_service.edit(row, actor=specialist, text="Kolleegi sõnastus")
    said = _press(signed_in, specialist, "tulemus", row, "salvesta", nahtud=shown, **typed)
    body = said.content.decode()
    assert waiting.CHANGED in body and "Kolleegi sõnastus" in body
    assert all(text in body for text in typed.values()) and "Salvesta" in body
    # Answered by a colleague meanwhile: the words stay to be copied, nothing is to be saved.
    shown = _token(specialist, "tulemus", row)
    _press(signed_in, specialist, "tulemus", row, "YES")
    said = _press(signed_in, specialist, "tulemus", row, "salvesta", nahtud=shown, **typed)
    body = said.content.decode()
    assert waiting.ANSWERED in body and all(text in body for text in typed.values())
    assert "Salvesta" not in body and "Loobu" in body

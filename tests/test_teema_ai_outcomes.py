"""«Koja ettepanekute arvestamine» on the Teema's «AI» tab and on Haldus (docs/adr/0264 §6–§8).

Owner, 20.12.2026: the model only points, the lawyer decides. The tab groups this Teema's
proposals under the opinion they came from and shows, under each, the places the model found
at every stage with its guess; a writer marks a proposal «Jah» / «Osaliselt» / «Ei» / «Ei tea»
with a note, chooses the place that shows it, rewords, merges, removes, restores and adds
proposals; a reader sees and decides nothing; a finding of another Teema is 404; only the
chosen place of a proposal marked «Jah» or «Osaliselt» becomes a Töövõidu kandidaat; nothing
simulated shows in production. No request leaves: the model is a `MockModel`.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.urls import reverse

import app.ai_helpers.outcomes_teema as outcomes_teema
from app.ai_helpers import ledger as ledger_service
from app.ai_helpers import outcomes, switches
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import (
    Helper,
    ProposalAction,
    ProposalStage,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, ProposalChange, ProposalOutcome
from app.core.enums import Visibility
from app.intelligence.models import MatterWorkVictory
from app.riigikogu import analysis
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db

TABLE = (
    "Eesti Kaubandus-Tööstuskoda. Ettepanek pikendada aruande esitamise tähtaega 30 päevani. "
    "Arvestatud. Tähtaega on eelnõus pikendatud.\n"
)
LATER = "§ 2. Aruande esitamise tähtaeg on 30 päeva ja seda ei lühendata.\n"
ACT = "§ 2. Aruande esitamise tähtaeg on 10 päeva, mida pikendada ei saa.\n"


@pytest.fixture(autouse=True)
def _document_ai_off(settings):
    settings.RIIGIKOGU_DOCUMENT_AI = False


def _opinion(matter: Any) -> Any:
    """A sent opinion of ``matter`` with extracted text, as `test_ai_helper_koda_said._sent`."""
    from app.documents.derivatives import DocumentDerivative, DocumentTextFragment
    from app.documents.enums import DerivativeStatus

    submission = factories.send_opinion_through_services(matter, factories.UserFactory())
    derivative = DocumentDerivative.objects.create(
        version=submission.final_version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text=TABLE)
    return submission


def _on(enabled: bool = True) -> Any:
    return switches.update(
        Helper.OUTCOMES, enabled=enabled, matters=[], owners=[], batch_size=20, actor=None
    )


def _ledger(submission: Any, *texts: str) -> list[KodaProposal]:
    return [
        KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=text,
            provision=f"§ {place}",
            quote="Teeme ettepaneku pikendada aruande esitamise tähtaega",
        )
        for place, text in enumerate(texts, 1)
    ]


def _evidence(text: str, document: str, title: str) -> outcomes.Evidence:
    return outcomes.Evidence(
        analysis.Source(document=document, text=text, digest=f"räsi-{document}"),
        title=title,
        url=f"https://www.riigikogu.ee/{document}",
    )


def _row(number: int, outcome: str, quote: str, document: str) -> dict[str, str]:
    return {
        "proposal": str(number),
        "outcome": outcome,
        "quote": quote,
        "document": document,
        "explanation": "Võrdlus.",
    }


def _stages(proposal: KodaProposal) -> dict[str, ProposalOutcome]:
    """One outcome of every stage, read by a `MockModel` through `outcomes.judge`."""
    t30 = "Aruande esitamise tähtaeg on 30 päeva"
    readings = [
        (ProposalStage.MINISTRY, TABLE, "tabel", "Tähtaega on eelnõus pikendatud.", "REFLECTED"),
        (ProposalStage.SUBMITTED, LATER, "esitatud", t30, "REFLECTED"),
        (ProposalStage.READING, LATER, "lugemine", t30, "PARTIAL"),
        (ProposalStage.ADOPTED, ACT, "akt", "Aruande esitamise tähtaeg on 10 päeva", "REVERSED"),
    ]
    rows: dict[str, ProposalOutcome] = {}
    for stage, text, document, quote, outcome in readings:
        model = analysis.MockModel(
            lambda prompt, o=outcome, q=quote, d=document: {"proposals": [_row(1, o, q, d)]}
        )
        done = outcomes.judge(
            proposals=[proposal],
            evidence=[_evidence(text, document, f"Allikas {document}")],
            stage=stage,
            official=stage == ProposalStage.MINISTRY,
            model=model,
        )
        (rows[stage],) = done.outcomes
    return rows


def _tab(matter: Any) -> str:
    return reverse("matters:matter_ai", kwargs={"pk": matter.pk})


def _post(client: Any, matter: Any, slug: str, key: Any, decision: str, **extra: Any) -> Any:
    return client.post(
        reverse("matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": slug}),
        {"leid": str(key), "otsus": decision, **extra},
    )


def _section(client: Any, matter: Any) -> str:
    tab = client.get(_tab(matter)).content.decode()
    return tab.split('id="ai-outcomes"', 1)[1].split("</section>", 1)[0]


@pytest.fixture
def ledger(specialist: Any) -> dict[str, Any]:
    _on()
    matter = factories.MatterFactory(owner=specialist, is_open=True)
    first, second = _opinion(matter), _opinion(matter)
    one, two = _ledger(first, "Pikendada tähtaega 30 päevani", "Jätta § 5 välja")
    (three,) = _ledger(second, "Lisada üleminekuaeg")
    rejected = KodaProposal.objects.create(
        submission=first,
        matter=matter,
        position=3,
        text="Leiutatud ettepanek",
        status=ProposalStatus.REJECTED,
        rejected_why="tsitaati arvamuse tekstist ei leitud",
    )
    return {
        "matter": matter,
        "opinions": (first, second),
        "proposals": (one, two, three),
        "rejected": rejected,
        "outcomes": _stages(one),
    }


def test_the_tab_groups_proposals_under_their_opinion_with_the_places_of_every_stage(
    client, specialist, ledger
):
    client.force_login(specialist)
    matter = ledger["matter"]
    first, second = ledger["opinions"]
    tab = client.get(_tab(matter)).content.decode()

    section = tab.split('id="ai-outcomes"', 1)[1].split("</section>", 1)[0]
    assert f"#koja-arvamus-{first.pk}-sisu" in section
    assert f"#koja-arvamus-{second.pk}-sisu" in section
    # Under the first opinion, its two proposals in order; the third under the second.
    head_first = section.index(f"#koja-arvamus-{first.pk}-sisu")
    head_second = section.index(f"#koja-arvamus-{second.pk}-sisu")
    one, two = section.index("Pikendada tähtaega 30 päevani"), section.index("Jätta § 5 välja")
    three = section.index("Lisada üleminekuaeg")
    if head_first < head_second:
        assert head_first < one < two < head_second < three
    else:
        assert head_second < three < head_first < one < two
    # Every stage, in procedural order.
    places = [
        section.index(label)
        for label in (
            "Ministeeriumi vastus",
            "Riigikogule esitatud eelnõu",
            "Riigikogu lugemine",
            "Vastuvõetud õigusakt",
        )
    ]
    assert places == sorted(places)
    # The model's guess in the owner's words, never a verdict of its own.
    for words in (
        "võib olla arvestatud",
        "ei paista arvestatud",
        "Otsene tõend",
        "Sisuline kokkulangevus, põhjuslikkust ei näita",
        "Näidis: mudeli vastus on simuleeritud.",
        "Tähtaega on eelnõus pikendatud.",
        "https://www.riigikogu.ee/tabel",
        "Allikas tabel",
        "Võrdlus.",
    ):
        assert words in section
    for verdict in ("Arvestatud", "Hiljem tagasi võetud", 'value="kinnita"'):
        assert verdict not in section
    # The rejected proposal is never shown.
    assert "Leiutatud ettepanek" not in tab
    # Every proposal offers the four marks; every place «Vali allikas».
    for value in Verdict.values:
        assert section.count(f'name="hinnang" value="{value}"') == 3
    assert section.count('value="vali"') == 4
    for label in ("Muuda", "Eemalda", "Ühenda", "Lisa ettepanek"):
        assert label in section


def test_a_proposal_row_has_no_date_column_so_its_text_takes_the_rows_width(
    client, specialist, ledger
):
    """KO 19.12.2026 («unreadable»): the proposal text sat in the 6 rem date column of
    `regwatch__row`, one word to a line, with «Jäta kõrvale» next to it."""
    import re
    from pathlib import Path

    client.force_login(specialist)
    section = _section(client, ledger["matter"])
    # Three proposals: each is a plain row; the places inside keep the date column.
    assert section.count('class="regwatch__row regwatch__row--plain" id="ettepanek-') == 3
    assert section.count('<li class="regwatch__row">') >= 4
    css = (Path(__file__).resolve().parent.parent / "static/css/app.css").read_text(
        encoding="utf-8"
    )
    plain = re.search(r"\.regwatch__row--plain\s*\{([^}]*)\}", css)
    assert plain is not None
    assert "grid-template-columns: minmax(0, 1fr) auto" in plain.group(1)
    # It comes before the narrow-screen rule, so a phone still gets one column.
    assert css.index(".regwatch__row--plain") < css.index(
        "@media (max-width: 720px) {\n  .regwatch__row {"
    )


def test_the_badge_counts_proposals_with_a_place_to_look_at_not_marked_yet(specialist, ledger):
    matter = ledger["matter"]
    # Only the first proposal has places; the other two have none to look at.
    assert outcomes_teema.badge(specialist, matter) == (1, True)
    assert ai_teema.tab_badge(specialist, matter) == 1
    ledger_service.mark(ledger["proposals"][0], actor=specialist, verdict=Verdict.UNSURE, note="")
    assert outcomes_teema.badge(specialist, matter) == (0, True)
    other = factories.MatterFactory(owner=specialist)
    assert outcomes_teema.badge(specialist, other) == (0, False)


def test_a_writer_marks_a_proposal_with_a_note_and_changes_the_mark(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    one = ledger["proposals"][0]
    answer = _post(
        client, matter, "ettepanek", one.pk, "margi", hinnang="PARTLY", markus="Tähtaeg 20 päeva."
    )
    assert answer.status_code == 302 and answer["Location"].endswith("#ai-outcomes")
    one.refresh_from_db()
    assert (one.verdict, one.note, one.marked_by) == ("PARTLY", "Tähtaeg 20 päeva.", specialist)
    section = _section(client, matter)
    assert "Osaliselt" in section and "Tähtaeg 20 päeva." in section
    assert specialist.display_name in section
    _post(client, matter, "ettepanek", one.pk, "margi", hinnang="YES", markus="")
    one.refresh_from_db()
    assert (one.verdict, one.note) == ("YES", "")
    marks = ProposalChange.objects.filter(proposal=one, action=ProposalAction.MARK)
    assert [c.after["verdict"] for c in marks] == ["PARTLY", "YES"]
    assert marks.last().before == {"verdict": "PARTLY", "note": "Tähtaeg 20 päeva."}
    with refused(ledger_service.UNKNOWN_VERDICT):
        outcomes_teema.decide_proposal(specialist, matter, str(one.pk), "margi", {"hinnang": "X"})


def test_choosing_a_source_and_setting_a_place_aside(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    rows = ledger["outcomes"]
    one = ledger["proposals"][0]

    _post(client, matter, "arvestamine", rows[ProposalStage.READING].pk, "vali")
    _post(client, matter, "arvestamine", rows[ProposalStage.ADOPTED].pk, "jata")
    one.refresh_from_db()
    for row in rows.values():
        row.refresh_from_db()
    assert one.chosen_outcome == rows[ProposalStage.READING]
    assert rows[ProposalStage.READING].status == ProposalStatus.ACCEPTED
    assert rows[ProposalStage.ADOPTED].status == ProposalStatus.DISMISSED
    section = _section(client, matter)
    assert "Aruande esitamise tähtaeg on 10 päeva" not in section
    assert section.count('aria-pressed="true">Vali allikas') == 1
    # The other choice replaces the first.
    _post(client, matter, "arvestamine", rows[ProposalStage.MINISTRY].pk, "vali")
    one.refresh_from_db()
    assert one.chosen_outcome == rows[ProposalStage.MINISTRY]


def test_edit_remove_and_restore(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    one, two, _ = ledger["proposals"]
    _post(client, matter, "ettepanek", one.pk, "muuda", tekst="  Tähtaeg   30 päeva ")
    one.refresh_from_db()
    assert one.text == "Tähtaeg 30 päeva"
    assert one.proposed_text == "Pikendada tähtaega 30 päevani"
    with refused(ledger_service.EMPTY):
        outcomes_teema.decide_proposal(specialist, matter, str(one.pk), "muuda", {"tekst": " "})

    _post(client, matter, "ettepanek", two.pk, "eemalda")
    two.refresh_from_db()
    assert two.status == ProposalStatus.DISMISSED and two.decided_by == specialist
    section = _section(client, matter)
    assert "Eemaldatud (1)" in section and 'value="taasta"' in section
    with refused(ledger_service.NOT_IN_LEDGER):
        outcomes_teema.decide_proposal(specialist, matter, str(two.pk), "eemalda", {})

    _post(client, matter, "ettepanek", two.pk, "taasta")
    two.refresh_from_db()
    assert two.status == ProposalStatus.ACCEPTED
    actions = list(
        ProposalChange.objects.filter(proposal__in=[one, two])
        .order_by("created_at")
        .values_list("action", flat=True)
    )
    assert actions == [ProposalAction.EDIT, ProposalAction.REMOVE, ProposalAction.RESTORE]


def test_merging_keeps_the_first_ask_and_shows_the_others_places_with_it(
    client, specialist, ledger
):
    client.force_login(specialist)
    matter = ledger["matter"]
    one, two, three = ledger["proposals"]
    url = reverse("matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": "ettepanek"})
    answer = client.post(url, {"otsus": "uhenda", "koos": [str(two.pk), str(one.pk)]})
    assert answer.status_code == 302
    one.refresh_from_db()
    two.refresh_from_db()
    assert one.status == ProposalStatus.ACCEPTED
    assert two.status == ProposalStatus.DISMISSED and two.merged_into == one
    with refused(ledger_service.TWO_NEEDED):
        outcomes_teema.decide_proposal(specialist, matter, "", "uhenda", _Many(koos=[str(one.pk)]))

    # Merge the survivor into a later opinion's proposal: the earlier opinion's ask stays.
    ledger_service.merge([three, one], actor=specialist)
    one.refresh_from_db()
    two.refresh_from_db()
    three.refresh_from_db()
    first, second = ledger["opinions"]
    kept, gone = (one, three) if first.sent_at <= second.sent_at else (three, one)
    assert kept.status == ProposalStatus.ACCEPTED and gone.merged_into == kept
    assert two.merged_into == kept

    # The kept one shows the places found for the one merged into it.
    groups = outcomes_teema.section(specialist, matter)["groups"]
    (item,) = [i for g in groups for i in g["proposals"]]
    assert item["proposal"] == kept and len(item["pointers"]) == 4
    assert {p.pk for p in item["merged"]} == {gone.pk, two.pk}
    # «Vali allikas» on the merged one's place sets the kept one's source.
    row = ledger["outcomes"][ProposalStage.READING]
    outcomes_teema.decide_outcome(specialist, matter, str(row.pk), "vali", {})
    kept.refresh_from_db()
    assert kept.chosen_outcome == row


class _Many(dict):
    def getlist(self, key: str) -> list[str]:
        return list(self.get(key, []))


def test_a_lawyer_adds_a_proposal_the_model_missed(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    first, _ = ledger["opinions"]
    answer = _post(client, matter, "arvamus", first.pk, "lisa", tekst="Kaotada aruande nõue")
    assert answer.status_code == 302
    added = KodaProposal.objects.get(text="Kaotada aruande nõue")
    assert added.by_hand and added.status == ProposalStatus.ACCEPTED
    assert added.submission == first and added.position == 4
    assert ProposalChange.objects.filter(proposal=added, action=ProposalAction.ADD).exists()
    assert "Kaotada aruande nõue" in _section(client, matter)
    other = factories.MatterFactory(owner=specialist)
    assert _post(client, other, "arvamus", first.pk, "lisa", tekst="x").status_code == 404


def test_a_reader_sees_and_decides_nothing(client, reader, ledger):
    client.force_login(reader)
    matter = ledger["matter"]
    tab = client.get(_tab(matter)).content.decode()
    assert "Pikendada tähtaega 30 päevani" in tab and "võib olla arvestatud" in tab
    for control in ('name="hinnang"', 'value="vali"', "Lisa töövõidu kandidaadiks", "Ühenda"):
        assert control not in tab
    row = ledger["outcomes"][ProposalStage.READING]
    assert _post(client, matter, "arvestamine", row.pk, "vali").status_code == 404
    one = ledger["proposals"][0]
    assert _post(client, matter, "ettepanek", one.pk, "margi", hinnang="YES").status_code == 404
    row.refresh_from_db()
    one.refresh_from_db()
    assert row.status == ProposalStatus.PENDING and one.verdict == ""


def test_an_outcome_or_proposal_of_another_teema_is_not_found(client, specialist, ledger):
    client.force_login(specialist)
    other = factories.MatterFactory(owner=specialist)
    row = ledger["outcomes"][ProposalStage.READING]
    one = ledger["proposals"][0]
    assert _post(client, other, "arvestamine", row.pk, "vali").status_code == 404
    assert _post(client, other, "ettepanek", one.pk, "eemalda").status_code == 404
    assert _post(client, ledger["matter"], "arvestamine", "ei-ole", "vali").status_code == 404
    # A rejected proposal is never one to decide.
    assert (
        _post(client, ledger["matter"], "ettepanek", ledger["rejected"].pk, "eemalda").status_code
        == 302
    )
    row.refresh_from_db()
    one.refresh_from_db()
    assert row.status == ProposalStatus.PENDING and one.status == ProposalStatus.ACCEPTED


def test_an_opinion_is_not_shown_to_a_user_who_may_not_see_it(specialist, administrator):
    _on()
    matter = factories.MatterFactory(owner=specialist, visibility=Visibility.RESTRICTED)
    hidden = _opinion(matter)
    (proposal,) = _ledger(hidden, "Peidetud ettepanek")
    _stages(proposal)
    groups = outcomes_teema.section(administrator, matter)["groups"]
    assert groups == [] and outcomes_teema.badge(administrator, matter) == (0, False)
    # A colleague who may read it sees it.
    assert outcomes_teema.badge(specialist, matter) == (1, True)


def test_only_the_chosen_place_of_a_proposal_marked_yes_becomes_a_work_victory_candidate(
    client, specialist, ledger
):
    client.force_login(specialist)
    matter = ledger["matter"]
    rows = ledger["outcomes"]
    reading = rows[ProposalStage.READING]
    one = ledger["proposals"][0]

    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "toovoit", {})
    outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "vali", {})
    # Chosen, but not marked: still not one.
    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "toovoit", {})
    ledger_service.mark(one, actor=specialist, verdict=Verdict.NO, note="")
    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "toovoit", {})
    assert not MatterWorkVictory.objects.exists()
    assert "Lisa töövõidu kandidaadiks" not in _section(client, matter)

    ledger_service.mark(one, actor=specialist, verdict=Verdict.YES, note="Komisjon arvestas.")
    assert _section(client, matter).count("Lisa töövõidu kandidaadiks") == 1
    answer = _post(client, matter, "arvestamine", reading.pk, "toovoit")
    assert answer.status_code == 302

    (victory,) = MatterWorkVictory.objects.all()
    assert victory.matter == matter and victory.title == "Pikendada tähtaega 30 päevani"
    assert victory.source_url == reading.source_url
    assert victory.detail.startswith(reading.quote)
    assert "Tõendi tugevus: sisuline kokkulangevus, põhjuslikkust ei näita." in victory.detail
    assert "Komisjon arvestas." in victory.detail
    assert "See on mudeli simuleeritud näidis." in victory.detail

    # Another place of the same proposal is not the chosen one.
    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(
            specialist, matter, str(rows[ProposalStage.MINISTRY].pk), "toovoit", {}
        )


def test_nothing_simulated_shows_in_production(client, specialist, ledger, settings):
    settings.APPLICATION_ENVIRONMENT = "production"
    client.force_login(specialist)
    matter = ledger["matter"]
    # Every place came from a MockModel: none shows, and none can be chosen.
    assert outcomes_teema.badge(specialist, matter) == (0, True)
    groups = outcomes_teema.section(specialist, matter)["groups"]
    assert all(not item["pointers"] for group in groups for item in group["proposals"])
    row = ledger["outcomes"][ProposalStage.READING]
    assert _post(client, matter, "arvestamine", row.pk, "vali").status_code == 404
    # A simulated proposal is not shown either.
    second = ledger["opinions"][1]
    KodaProposal.objects.create(
        submission=second, matter=matter, position=9, text="Simuleeritud ettepanek", mocked=True
    )
    groups = outcomes_teema.section(specialist, matter)["groups"]
    texts = [item["proposal"].text for group in groups for item in group["proposals"]]
    assert "Simuleeritud ettepanek" not in texts and "Lisada üleminekuaeg" in texts


def test_the_section_is_off_with_its_helper(client, specialist, ledger):
    _on(enabled=False)
    client.force_login(specialist)
    matter = ledger["matter"]
    assert ai_teema.tab_badge(specialist, matter) is None
    row = ledger["outcomes"][ProposalStage.READING]
    assert _post(client, matter, "arvestamine", row.pk, "vali").status_code == 404


def test_a_merge_carries_the_mark_note_and_source_so_statistika_keeps_them(specialist, ledger):
    one, two, _ = ledger["proposals"]
    reading = ledger["outcomes"][ProposalStage.READING]
    ledger_service.choose_source(reading, actor=specialist, proposal=one)
    ledger_service.mark(one, actor=specialist, verdict=Verdict.YES, note="Komisjon arvestas.")
    ledger_service.mark(two, actor=specialist, verdict=Verdict.NO, note="Teine märkus.")
    # The earlier ask is kept: «one» keeps its own mark and source and gains the note.
    kept = ledger_service.merge([two, one], actor=specialist)
    assert kept == one
    one.refresh_from_db()
    assert one.verdict == Verdict.YES and one.chosen_outcome == reading
    assert one.note == "Komisjon arvestas.\n\nTeine märkus."
    # An unmarked kept one takes the merged one's mark and source.
    first, _second = ledger["opinions"]
    later = KodaProposal.objects.create(
        submission=first, matter=first.matter, position=7, text="Hilisem", status="ACCEPTED"
    )
    earlier = KodaProposal.objects.create(
        submission=first, matter=first.matter, position=0, text="Varasem", status="ACCEPTED"
    )
    ledger_service.mark(later, actor=specialist, verdict=Verdict.PARTLY, note="")
    ledger_service.merge([later, earlier], actor=specialist)
    earlier.refresh_from_db()
    assert (earlier.verdict, earlier.marked_by) == (Verdict.PARTLY, specialist)


def test_restoring_a_merged_proposal_gives_back_the_ones_merged_into_it(specialist, ledger):
    one, two, _ = ledger["proposals"]
    first, _ = ledger["opinions"]
    third = KodaProposal.objects.create(
        submission=first, matter=first.matter, position=5, text="Kolmas", status="ACCEPTED"
    )
    ledger_service.merge([two, third], actor=specialist)  # third into two
    ledger_service.merge([one, two], actor=specialist)  # two into one; third moves to one
    third.refresh_from_db()
    assert third.merged_into == one
    ledger_service.restore(two, actor=specialist)
    two.refresh_from_db()
    third.refresh_from_db()
    assert two.status == ProposalStatus.ACCEPTED and two.merged_into is None
    assert third.merged_into == two and third.status == ProposalStatus.DISMISSED


def test_a_chosen_place_stays_when_a_later_reading_replaces_it(client, specialist, ledger):
    matter = ledger["matter"]
    one = ledger["proposals"][0]
    reading = ledger["outcomes"][ProposalStage.READING]
    outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "vali", {})
    ledger_service.mark(one, actor=specialist, verdict=Verdict.YES, note="")
    newer, new = outcomes.record(
        one,
        stage=ProposalStage.READING,
        outcome="NOT_REFLECTED",
        evidence_level="INSUFFICIENT",
        official=False,
        quote="Uus lõik.",
        evidence=_evidence("Uus lõik.", "uus", "Uus allikas"),
    )
    reading.refresh_from_db()
    assert new and not reading.current
    (item,) = [
        i
        for g in outcomes_teema.section(specialist, matter)["groups"]
        for i in g["proposals"]
        if i["proposal"] == one
    ]
    shown = {p["row"].pk: p["chosen"] for p in item["pointers"]}
    assert shown[reading.pk] is True and newer.pk in shown
    # The chosen place still makes a Töövõidu kandidaat.
    outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "toovoit", {})
    assert MatterWorkVictory.objects.count() == 1

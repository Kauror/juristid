"""«Koja ettepanekute arvestamine» on the Teema's «AI» tab and on Haldus (docs/adr/0264 §6–§8).

The tab groups this Teema's proposals under the opinion they came from and shows what
became of each at every stage; a writer confirms or sets aside an outcome and sets a
proposal aside; a reader sees and decides nothing; a finding of another Teema is 404;
a decided one is refused; only a confirmed outcome becomes a Töövõidu kandidaat; nothing
simulated shows in production. No request leaves: the model is a `MockModel`.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.urls import reverse

import app.ai_helpers.outcomes_teema as outcomes_teema
from app.ai_helpers import outcomes, switches
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import EvidenceLevel, Helper, Outcome, ProposalStage, ProposalStatus
from app.ai_helpers.models import KodaProposal, ProposalOutcome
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


def _post(client: Any, matter: Any, slug: str, key: Any, decision: str) -> Any:
    return client.post(
        reverse("matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": slug}),
        {"leid": str(key), "otsus": decision},
    )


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


def test_the_tab_groups_proposals_under_their_opinion_with_outcomes_of_every_stage(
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
    # Every stage, in procedural order, with its words.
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
    for words in (
        "Arvestatud",
        "Osaliselt",
        "Hiljem tagasi võetud",
        "Otsene tõend",
        "Sisuline kokkulangevus, põhjuslikkust ei näita",
        "Näidis: mudeli vastus on simuleeritud.",
        "Tähtaega on eelnõus pikendatud.",
        "https://www.riigikogu.ee/tabel",
        "Allikas tabel",
        "Võrdlus.",
    ):
        assert words in section
    # The rejected proposal is never shown.
    assert "Leiutatud ettepanek" not in tab
    # Every waiting outcome offers the decision, and every proposal «Jäta kõrvale».
    # The official one counts at once, and a person may still set it aside.
    assert section.count('value="kinnita"') == 4
    decide_key = reverse(
        "matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": "ettepanek"}
    )
    assert section.count(decide_key) == 3


def test_a_proposal_row_has_no_date_column_so_its_text_takes_the_rows_width(
    client, specialist, ledger
):
    """KO 19.12.2026 («unreadable»): the proposal text sat in the 6 rem date column of
    `regwatch__row`, one word to a line, with «Jäta kõrvale» next to it."""
    import re
    from pathlib import Path

    client.force_login(specialist)
    section = (
        client.get(_tab(ledger["matter"]))
        .content.decode()
        .split('id="ai-outcomes"', 1)[1]
        .split("</section>", 1)[0]
    )
    # Three proposals: each is a plain row; the outcome rows inside keep the date column.
    assert section.count('<li class="regwatch__row regwatch__row--plain">') == 3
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


def test_the_badge_counts_what_waits(specialist, ledger):
    matter = ledger["matter"]
    waiting, anything = outcomes_teema.badge(specialist, matter)
    assert (waiting, anything) == (4, True)
    assert ai_teema.tab_badge(specialist, matter) == 4
    outcomes.decide(ledger["outcomes"][ProposalStage.MINISTRY], actor=specialist, accept=True)
    assert outcomes_teema.badge(specialist, matter) == (3, True)
    other = factories.MatterFactory(owner=specialist)
    assert outcomes_teema.badge(specialist, other) == (0, False)


def test_a_writer_confirms_and_sets_aside(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    rows = ledger["outcomes"]
    two = ledger["proposals"][1]

    answer = _post(client, matter, "arvestamine", rows[ProposalStage.READING].pk, "kinnita")
    assert answer.status_code == 302 and answer["Location"].endswith("#ai-outcomes")
    _post(client, matter, "arvestamine", rows[ProposalStage.ADOPTED].pk, "jata")
    _post(client, matter, "ettepanek", two.pk, "jata")

    for row in rows.values():
        row.refresh_from_db()
    two.refresh_from_db()
    assert rows[ProposalStage.READING].status == ProposalStatus.ACCEPTED
    assert rows[ProposalStage.READING].decided_by == specialist
    assert rows[ProposalStage.ADOPTED].status == ProposalStatus.DISMISSED
    assert two.status == ProposalStatus.DISMISSED and two.decided_by == specialist

    tab = client.get(_tab(matter)).content.decode()
    assert f"Kinnitas {specialist.display_name}" in tab
    assert f"Kõrvale jättis {specialist.display_name}" in tab
    assert "Jätta § 5 välja" not in tab


def test_a_decided_one_is_refused(specialist, ledger):
    matter = ledger["matter"]
    row = ledger["outcomes"][ProposalStage.READING]
    outcomes_teema.decide_outcome(specialist, matter, str(row.pk), "kinnita", {})
    with refused(outcomes.ALREADY):
        outcomes_teema.decide_outcome(specialist, matter, str(row.pk), "jata", {})
    with refused(outcomes_teema.UNKNOWN):
        outcomes_teema.decide_outcome(
            specialist, matter, str(ledger["outcomes"][ProposalStage.ADOPTED].pk), "muu", {}
        )
    one = ledger["proposals"][0]
    outcomes_teema.decide_proposal(specialist, matter, str(one.pk), "jata", {})
    with refused("See ettepanek on juba otsustatud."):
        outcomes_teema.decide_proposal(specialist, matter, str(one.pk), "jata", {})


def test_a_reader_sees_and_decides_nothing(client, reader, ledger):
    client.force_login(reader)
    matter = ledger["matter"]
    tab = client.get(_tab(matter)).content.decode()
    assert "Pikendada tähtaega 30 päevani" in tab and "Arvestatud" in tab
    assert 'value="kinnita"' not in tab and "Lisa töövõidu kandidaadiks" not in tab
    row = ledger["outcomes"][ProposalStage.READING]
    assert _post(client, matter, "arvestamine", row.pk, "kinnita").status_code == 404
    row.refresh_from_db()
    assert row.status == ProposalStatus.PENDING


def test_an_outcome_or_proposal_of_another_teema_is_not_found(client, specialist, ledger):
    client.force_login(specialist)
    other = factories.MatterFactory(owner=specialist)
    row = ledger["outcomes"][ProposalStage.READING]
    one = ledger["proposals"][0]
    assert _post(client, other, "arvestamine", row.pk, "kinnita").status_code == 404
    assert _post(client, other, "ettepanek", one.pk, "jata").status_code == 404
    assert _post(client, ledger["matter"], "arvestamine", "ei-ole", "kinnita").status_code == 404
    # A rejected proposal is never one to decide.
    assert (
        _post(client, ledger["matter"], "ettepanek", ledger["rejected"].pk, "jata").status_code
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
    assert outcomes_teema.badge(specialist, matter) == (4, True)


def test_only_a_confirmed_outcome_becomes_a_work_victory_candidate(client, specialist, ledger):
    client.force_login(specialist)
    matter = ledger["matter"]
    rows = ledger["outcomes"]
    reading = rows[ProposalStage.READING]

    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(specialist, matter, str(reading.pk), "toovoit", {})
    assert not MatterWorkVictory.objects.exists()
    tab = client.get(_tab(matter)).content.decode()
    assert "Lisa töövõidu kandidaadiks" not in tab

    outcomes.decide(reading, actor=specialist, accept=True)
    tab = client.get(_tab(matter)).content.decode()
    assert tab.count("Lisa töövõidu kandidaadiks") == 1
    answer = _post(client, matter, "arvestamine", reading.pk, "toovoit")
    assert answer.status_code == 302

    (victory,) = MatterWorkVictory.objects.all()
    assert victory.matter == matter and victory.title == "Pikendada tähtaega 30 päevani"
    assert victory.source_url == reading.source_url
    assert victory.detail.startswith(reading.quote)
    assert "Tõendi tugevus: sisuline kokkulangevus, põhjuslikkust ei näita." in victory.detail
    assert "See on mudeli simuleeritud näidis." in victory.detail

    # A confirmed outcome that found nothing reflected is not one.
    ministry = rows[ProposalStage.MINISTRY]
    ministry.outcome = Outcome.NOT_REFLECTED
    ministry.evidence_level = EvidenceLevel.DIRECT
    ministry.save()
    outcomes.decide(ministry, actor=specialist, accept=True)
    with refused(outcomes_teema.NOT_CONFIRMED):
        outcomes_teema.decide_outcome(specialist, matter, str(ministry.pk), "toovoit", {})


def test_nothing_simulated_shows_in_production(client, specialist, ledger, settings):
    settings.APPLICATION_ENVIRONMENT = "production"
    client.force_login(specialist)
    matter = ledger["matter"]
    # Every outcome came from a MockModel: none shows, and none can be decided.
    assert outcomes_teema.badge(specialist, matter) == (0, True)
    groups = outcomes_teema.section(specialist, matter)["groups"]
    assert all(not item["outcomes"] for group in groups for item in group["proposals"])
    row = ledger["outcomes"][ProposalStage.READING]
    assert _post(client, matter, "arvestamine", row.pk, "kinnita").status_code == 404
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
    assert _post(client, matter, "arvestamine", row.pk, "kinnita").status_code == 404

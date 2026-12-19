"""Statistika's «Koja ettepanekute arvestamine» block (docs/adr/0264; owner, 19.12.2026).

The block counts the ledger of koda's proposals for the department: drawn only while the
helper is on for the whole department and the period holds a proposal; an official outcome
counts at once, a text match only once a lawyer confirmed it (`outcomes.counted`); a
proposal's result is its latest stage's counted outcome; coverage is always beside it. Every
number opens exactly the proposals it counted. No figure is ever one person's, and the
block is not part of the MCP / «Küsi andmetelt» surface.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.ai_helpers import outcomes, switches
from app.ai_helpers.enums import EvidenceLevel, Helper, Outcome, ProposalStage, ProposalStatus
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.matters.models import Matter
from app.reporting import opinion_stats as stats
from app.reporting import proposal_outcomes
from app.riigikogu import analysis
from app.submissions.models import Submission
from tests import factories

pytestmark = pytest.mark.django_db

TITLE = "Koja ettepanekute arvestamine"
YEAR_2026 = {"periood": "aasta", "aasta": "2026"}
SENT = dt.datetime(2026, 6, 1, 10, tzinfo=dt.UTC)


def _on(*, matters: Any = (), owners: Any = ()) -> None:
    switches.update(
        Helper.OUTCOMES,
        enabled=True,
        matters=list(matters),
        owners=list(owners),
        batch_size=20,
        actor=None,
    )


def _opinion(sent: dt.datetime = SENT, **matter: Any) -> Submission:
    actor = factories.UserFactory()
    submission = factories.send_opinion_through_services(factories.MatterFactory(**matter), actor)
    Submission.objects.filter(pk=submission.pk).update(sent_at=sent)
    submission.refresh_from_db()
    return submission


def _proposals(*texts: str, submission: Submission | None = None, **more: Any) -> list[Any]:
    submission = submission or _opinion()
    return [
        KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=text,
            quote="Teeme ettepaneku",
            **more,
        )
        for place, text in enumerate(texts, 1)
    ]


def _outcome(
    proposal: Any,
    outcome: str = Outcome.REFLECTED,
    *,
    official: bool = True,
    stage: str = ProposalStage.MINISTRY,
    mocked: bool = False,
) -> ProposalOutcome:
    level = outcomes.level_of(outcome, official=official)
    row, _new = outcomes.record(
        proposal,
        stage=stage,
        outcome=outcome,
        evidence_level=level,
        official=official and outcome != Outcome.INSUFFICIENT,
        quote="Arvestatud.",
        evidence=outcomes.Evidence(
            analysis.Source(document="tabel", text="Arvestatud.", digest="r", label="T")
        ),
        mocked=mocked,
    )
    return row


def _block(user: Any) -> proposal_outcomes.Block | None:
    period = stats.parse_period(YEAR_2026, dt.date(2026, 12, 19))
    return proposal_outcomes.block(user, period, lambda **params: json.dumps(params))


def _count(block: Any, key: str) -> int:
    lines = {line.key: line for line in [*block.coverage, *block.outcomes, *block.levels]}
    return int(lines[key].count)


def _page(client: Any, user: Any, **params: str) -> str:
    client.force_login(user)
    response = client.get(reverse("reporting:dashboard"), {**YEAR_2026, **params})
    assert response.status_code == 200
    return str(response.content.decode())


def _listed(client: Any, **params: str) -> list[str]:
    response = client.get(reverse("reporting:proposal_rows"), {**YEAR_2026, **params})
    assert response.status_code == 200
    body = response.content.decode()
    return re.findall(r'#ai-outcomes">([^<]+)</a></td>', body)


# -- when the block is drawn ---------------------------------------------------------


def test_the_block_is_absent_while_the_helper_is_off(client, specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    assert TITLE not in _page(client, specialist)
    assert client.get(reverse("reporting:proposal_rows")).status_code == 404


def test_the_block_is_absent_while_the_ledger_is_empty(client, specialist):
    _on()
    assert _block(specialist) is None
    assert TITLE not in _page(client, specialist)


def test_the_block_is_absent_while_the_helper_runs_over_listed_teemad(client, specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _on(matters=[proposal.matter])
    assert _block(specialist) is None
    assert TITLE not in _page(client, specialist)
    assert client.get(reverse("reporting:proposal_rows")).status_code == 404


def test_the_block_is_absent_while_the_helper_runs_over_listed_vastutajad(client, specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _on(owners=[factories.UserFactory()])
    assert _block(specialist) is None
    assert TITLE not in _page(client, specialist)


def test_the_block_is_drawn_for_the_whole_department(client, specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _on()
    body = _page(client, specialist)
    assert TITLE in body
    for label in ("Ettepanekud", "Tulemusega", "Tulemuseta", "Arvestatud", "Otsene tõend"):
        assert f'<span class="statkey__label">{label}</span>' in body


def _no_tokens(body: str) -> str:
    body = re.sub(r'nonce="[^"]*"', "", body)
    return re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", body)


def test_with_the_helper_off_the_page_is_unchanged_and_costs_one_lookup(
    client, specialist, monkeypatch
):
    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _page(client, specialist)  # warm the caches
    with CaptureQueriesContext(connection) as off:
        body_off = _page(client, specialist)
    monkeypatch.setattr(proposal_outcomes, "block", lambda *a, **k: None)
    with CaptureQueriesContext(connection) as without:
        body_without = _page(client, specialist)
    assert _no_tokens(body_off) == _no_tokens(body_without)
    assert len(off) == len(without) + 1


# -- what counts ---------------------------------------------------------------------


def test_an_official_outcome_counts_at_once_and_is_shown_as_official(specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    row = _outcome(proposal, official=True)
    assert row.status == ProposalStatus.PENDING
    _on()
    block = _block(specialist)
    assert block is not None
    assert _count(block, "tulemusega") == 1 and _count(block, Outcome.REFLECTED) == 1
    assert _count(block, EvidenceLevel.DIRECT) == 1
    assert _count(block, EvidenceLevel.ALIGNMENT) == 0


def test_a_text_match_counts_only_once_a_lawyer_confirmed_it(specialist):
    (proposal,) = _proposals("Pikendada tähtaega")
    row = _outcome(proposal, official=False, stage=ProposalStage.READING)
    _on()
    block = _block(specialist)
    assert block is not None and _count(block, "tulemusega") == 0
    assert _count(block, "tulemuseta") == 1
    outcomes.decide(row, actor=factories.UserFactory(), accept=True)
    block = _block(specialist)
    assert block is not None and _count(block, "tulemusega") == 1
    assert _count(block, EvidenceLevel.ALIGNMENT) == 1
    assert _count(block, EvidenceLevel.DIRECT) == 0


def test_set_aside_outcomes_and_dismissed_or_rejected_proposals_are_not_counted(specialist):
    kept, aside = _proposals("Pikendada tähtaega", "Jätta § 5 välja")
    _outcome(kept)
    outcomes.decide(_outcome(aside), actor=factories.UserFactory(), accept=False)
    submission = kept.submission
    for place, status in ((3, ProposalStatus.DISMISSED), (4, ProposalStatus.REJECTED)):
        gone = KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=f"Ei loe {place}",
            status=status,
        )
        _outcome(gone)
    _on()
    block = _block(specialist)
    assert block is not None
    assert _count(block, "koik") == 2
    assert _count(block, "tulemusega") == 1 and _count(block, "tulemuseta") == 1


def test_the_result_is_the_latest_stages_counted_outcome(specialist):
    early, late = _proposals("Pikendada tähtaega", "Jätta § 5 välja")
    _outcome(early, Outcome.NOT_REFLECTED, stage=ProposalStage.MINISTRY)
    _outcome(early, Outcome.PARTIAL, stage=ProposalStage.ADOPTED)
    # A later stage's text match not yet confirmed does not replace the counted one.
    _outcome(late, Outcome.REFLECTED, stage=ProposalStage.MINISTRY)
    _outcome(late, Outcome.REFLECTED, official=False, stage=ProposalStage.READING)
    _on()
    block = _block(specialist)
    assert block is not None
    assert _count(block, Outcome.PARTIAL) == 1 and _count(block, Outcome.REFLECTED) == 1
    assert _count(block, Outcome.NOT_REFLECTED) == 0
    assert _count(block, EvidenceLevel.DIRECT) == 2


def test_coverage_is_shown_beside_the_result(client, specialist):
    a, _b, _c = _proposals("Üks", "Kaks", "Kolm")
    _outcome(a)
    _on()
    body = _page(client, specialist)
    rows = dict(
        re.findall(
            r'<span class="statkey__label">(Ettepanekud|Tulemusega|Tulemuseta)</span>\s*'
            r'<span class="statkey__value"><a href="[^"]*">(\d+)</a></span>',
            body,
        )
    )
    assert rows == {"Ettepanekud": "3", "Tulemusega": "1", "Tulemuseta": "2"}


def test_the_period_follows_the_opinions_sent_date(specialist):
    (inside,) = _proposals("Sees")
    (outside,) = _proposals("Väljas", submission=_opinion(dt.datetime(2025, 6, 1, tzinfo=dt.UTC)))
    _outcome(inside)
    _outcome(outside)
    _on()
    block = _block(specialist)
    assert block is not None and _count(block, "koik") == 1
    period_2025 = stats.parse_period({"periood": "aasta", "aasta": "2025"}, dt.date(2026, 12, 19))
    rows = proposal_outcomes.rows(specialist, period_2025)
    assert [r.proposal.text for r in rows] == ["Väljas"]


def test_test_data_teemad_are_not_counted(specialist):
    from app.matters.enums import MatterDataClass

    (proposal,) = _proposals("Pikendada tähtaega")
    Matter.objects.filter(pk=proposal.matter_id).update(data_class=MatterDataClass.TEST)
    _on()
    assert _block(specialist) is None


def test_nothing_mocked_is_counted_in_production(specialist, settings):
    real, fake = _proposals("Päris", "Näidis")
    KodaProposal.objects.filter(pk=fake.pk).update(mocked=True)
    (also,) = _proposals("Näidise tulemus")
    _outcome(real)
    _outcome(fake)
    _outcome(also, mocked=True)
    _on()
    block = _block(specialist)
    assert block is not None and _count(block, "koik") == 3
    assert _count(block, "tulemusega") == 3
    settings.APPLICATION_ENVIRONMENT = "production"
    block = _block(specialist)
    assert block is not None
    assert _count(block, "koik") == 2 and _count(block, "tulemusega") == 1


# -- every number opens its list -------------------------------------------------------


def test_every_numbers_list_holds_exactly_the_proposals_counted(client, specialist):
    official, matched, waiting, _nothing = _proposals("Ametlik", "Tekst", "Ootel", "Tühi")
    _outcome(official, Outcome.NOT_REFLECTED)
    outcomes.decide(
        _outcome(matched, official=False, stage=ProposalStage.READING),
        actor=factories.UserFactory(),
        accept=True,
    )
    _outcome(waiting, official=False, stage=ProposalStage.READING)
    _on()
    body = _page(client, specialist)
    client.force_login(specialist)
    assert sorted(_listed(client)) == sorted(["Ametlik", "Tekst", "Ootel", "Tühi"])
    assert sorted(_listed(client, naita="tulemusega")) == ["Ametlik", "Tekst"]
    assert sorted(_listed(client, naita="tulemuseta")) == ["Ootel", "Tühi"]
    assert _listed(client, tulemus=Outcome.NOT_REFLECTED) == ["Ametlik"]
    assert _listed(client, tulemus=Outcome.REFLECTED) == ["Tekst"]
    assert _listed(client, toend=EvidenceLevel.ALIGNMENT) == ["Tekst"]
    assert _listed(client, toend=EvidenceLevel.DIRECT) == ["Ametlik"]
    # Each number on the page links to a list of exactly that many rows.
    block = body[body.index(TITLE) :]
    for href, count in re.findall(r'<a href="(/statistika/ettepanekud/[^"]+)">(\d+)</a>', block):
        listed = client.get(href.replace("&amp;", "&")).content.decode()
        assert len(re.findall(r'#ai-outcomes">[^<]+</a></td>', listed)) == int(count), href
    # Every row opens the Teema's «AI» tab at the outcomes.
    listed = client.get(reverse("reporting:proposal_rows"), YEAR_2026).content.decode()
    url = reverse("matters:matter_ai", kwargs={"pk": official.matter_id}) + "#ai-outcomes"
    assert url in listed


# -- no figure is one person's ---------------------------------------------------------


def test_no_figure_is_one_persons(client, specialist):
    owner = factories.UserFactory(display_name="Mari Maasikas")
    (proposal,) = _proposals("Pikendada tähtaega", submission=_opinion(owner=owner))
    _outcome(proposal)
    _on()
    assert TITLE in _page(client, specialist)
    # Narrowed to one lawyer, the page draws no block.
    assert TITLE not in _page(client, specialist, jurist=f"u:{owner.pk}")
    narrowed = _page(client, specialist, jurist="Mari Maasikas")
    assert TITLE not in narrowed
    # The list names no person.
    listed = client.get(reverse("reporting:proposal_rows"), YEAR_2026).content.decode()
    assert "Pikendada tähtaega" in listed and "Mari Maasikas" not in listed
    assert ">Jurist<" not in listed and ">Vastutaja<" not in listed
    # «Minu statistika» never shows it.
    client.force_login(owner)
    mine = client.get(reverse("matters:my_statistics")).content.decode()
    assert TITLE not in mine


# -- not on the MCP / «Küsi andmetelt» surface ---------------------------------------


def test_the_mcp_surface_does_not_expose_it(specialist):
    from app.mcp_server import query_data, readers
    from app.reporting.metric_catalogue import CATALOGUE
    from app.stats_chat import tools

    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _on()
    words = ("arvestamine", "proposal_outcome", "kodaproposal", "ettepanekud/")
    answer = json.dumps(readers.opinion_statistics(specialist, year=2026), default=str).lower()
    catalogue = json.dumps([str(key) for key in CATALOGUE]).lower()
    catalogue += json.dumps([str(d) for d in CATALOGUE.values()], default=str).lower()
    described = json.dumps(query_data.describe(), default=str).lower()
    defined = json.dumps(tools.definitions(), default=str).lower()
    for text in (answer, catalogue, described, defined):
        for word in words:
            assert word not in text, word

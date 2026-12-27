"""Statistika's «Koja ettepanekute arvestamine» block (docs/adr/0264; owner, 19.12.2026).

The block counts the ledger of koda's proposals for the department: drawn only while the helper
is on for the whole department and the period holds a proposal; a proposal counts as confirmed
only once a lawyer marked it «Jah», «Osaliselt» or «Ei» (owner, 20.12.2026); what only the model
found is its own figure (27.12.2026, tests/test_proposal_results.py); a merged or removed
proposal is out of the ledger; coverage is always beside it. Every number opens exactly the
proposals it counted. No figure is ever one person's, and the block is not on the MCP surface.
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

from app.ai_helpers import ledger, outcomes, switches
from app.ai_helpers.enums import (
    EvidenceLevel,
    Helper,
    Outcome,
    ProposalStage,
    ProposalStatus,
    Verdict,
)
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
    lines = {line.key: line for line in [*block.coverage, *block.confirmed.lines]}
    lines[block.confirmed.key] = block.confirmed
    return int(lines[key].count)


def _mark(proposal: Any, verdict: str = Verdict.YES) -> None:
    ledger.mark(proposal, actor=factories.UserFactory(), verdict=verdict, note="")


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
    _mark(proposal)
    body = _page(client, specialist)
    assert "Juristi kinnitatud" in body and "AI:" not in body
    for label in ("Ettepanekud", "Tulemus teadmata", "Jah", "Osaliselt", "Ei"):
        assert f'<span class="statkey__label">{label}</span>' in body
    # «Ei tea» is no longer an answer (owner, 20.12.2026, mockup 3).
    for gone in ("Arvestatud", "Otsene tõend", "Sisuline kokkulangevus", "Ei tea"):
        assert f'<span class="statkey__label">{gone}' not in body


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


def test_nothing_the_model_found_is_confirmed_until_a_lawyer_marks_the_proposal(specialist):
    official, matched = _proposals("Ametlik", "Tekst")
    _outcome(official, official=True)
    outcomes.decide(
        _outcome(matched, official=False, stage=ProposalStage.READING),
        actor=factories.UserFactory(),
        accept=True,
    )
    _on()
    block = _block(specialist)
    assert block is not None
    assert _count(block, "tulemusega") == 0 and _count(block, "tulemuseta") == 0
    assert block.ai.count == 2
    _mark(official, Verdict.NO)
    _mark(matched, Verdict.PARTLY)
    block = _block(specialist)
    assert block is not None and _count(block, "tulemusega") == 2 and block.ai.count == 0
    assert _count(block, Verdict.NO) == 1 and _count(block, Verdict.PARTLY) == 1
    assert _count(block, Verdict.YES) == 0


def test_a_proposal_marked_without_any_place_found_counts(specialist):
    (proposal,) = _proposals("Käsitsi hinnatud")
    _on()
    _mark(proposal, Verdict.NO)
    block = _block(specialist)
    assert block is not None and _count(block, Verdict.NO) == 1


def test_removed_merged_dismissed_or_rejected_proposals_are_not_counted(specialist):
    kept, removed, merged = _proposals("Pikendada tähtaega", "Jätta § 5 välja", "Kordus")
    actor = factories.UserFactory()
    for proposal in (kept, removed, merged):
        _mark(proposal)
    ledger.remove(removed, actor=actor)
    ledger.merge([kept, merged], actor=actor)
    submission = kept.submission
    for place, status in ((4, ProposalStatus.DISMISSED), (5, ProposalStatus.REJECTED)):
        KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=f"Ei loe {place}",
            status=status,
            verdict=Verdict.YES,
        )
    _on()
    block = _block(specialist)
    assert block is not None
    assert _count(block, "koik") == 1 and _count(block, Verdict.YES) == 1


def test_coverage_is_shown_beside_the_result(client, specialist):
    a, _b, _c = _proposals("Üks", "Kaks", "Kolm")
    _mark(a)
    _on()
    body = _page(client, specialist)
    rows = dict(
        re.findall(
            r'<span class="statkey__label">(Ettepanekud|Tulemus teadmata)</span>\s*'
            r'<span class="statkey__value"><a href="[^"]*">(\d+)</a></span>',
            body,
        )
    )
    assert rows == {"Ettepanekud": "3", "Tulemus teadmata": "2"}
    assert re.search(r'Juristi kinnitatud <a class="statsuccess__value" href="[^"]*">1</a>', body)


def test_the_period_follows_the_opinions_sent_date(specialist):
    (inside,) = _proposals("Sees")
    (outside,) = _proposals("Väljas", submission=_opinion(dt.datetime(2026, 2, 2, tzinfo=dt.UTC)))
    _outcome(inside)
    _outcome(outside)
    _on()
    for start, end, text in (
        ("2026-06-01", "2026-06-30", "Sees"),
        ("2026-02-01", "2026-02-28", "Väljas"),
    ):
        chosen = {"periood": "vali", "alates": start, "kuni": end}
        period = stats.parse_period(chosen, dt.date(2026, 12, 19))
        rows = proposal_outcomes.rows(proposal_outcomes.answers(specialist, period))
        assert [r.proposal.text for r in rows] == [text]


def test_an_opinion_sent_before_2016_is_never_counted_or_listed(client, specialist):
    _on()
    new_years_eve = dt.datetime(2015, 12, 31, 21, 59, tzinfo=dt.UTC)  # 23:59 in Tallinn
    old = _proposals("Vana", "Vana vastusega", submission=_opinion(sent=new_years_eve))
    _mark(old[1])
    long_period = {"periood": "vali", "alates": "2014-01-01", "kuni": "2026-12-19"}
    period = stats.parse_period(long_period, dt.date(2026, 12, 19))
    assert (period.start, period.end) == (dt.date(2014, 1, 1), dt.date(2026, 12, 19))

    # Nothing but older opinions: no block, and nothing in the list behind it.
    assert proposal_outcomes.block(specialist, period, lambda **p: "") is None
    assert TITLE not in _page(client, specialist, **long_period)
    assert _listed(client, **long_period) == []

    # Beside a newer one only the newer one counts, from the first minute of the year on.
    _proposals("Uus", submission=_opinion(sent=new_years_eve + dt.timedelta(minutes=1)))
    block = proposal_outcomes.block(specialist, period, lambda **p: "")
    assert block is not None
    assert (block.total, block.confirmed.count) == (1, 0)
    assert [
        row.proposal.text
        for row in proposal_outcomes.rows(proposal_outcomes.answers(specialist, period))
    ] == ["Uus"]
    assert len(_listed(client, **long_period)) == 1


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
    for proposal in (real, fake, also):
        _mark(proposal)
    _on()
    block = _block(specialist)
    assert block is not None and _count(block, "koik") == 3
    assert _count(block, "tulemusega") == 3
    settings.APPLICATION_ENVIRONMENT = "production"
    block = _block(specialist)
    assert block is not None
    assert _count(block, "koik") == 2 and _count(block, "tulemusega") == 2


# -- every number opens its list -------------------------------------------------------


def test_every_numbers_list_holds_exactly_the_proposals_counted(client, specialist):
    yes, partly, no, other_no, _nothing = _proposals("Jah1", "Osa", "Ei1", "Ei2", "Tühi")
    _mark(yes, Verdict.YES)
    _mark(partly, Verdict.PARTLY)
    _mark(no, Verdict.NO)
    _mark(other_no, Verdict.NO)
    chosen = _outcome(yes)
    ledger.choose_source(chosen, actor=factories.UserFactory(), proposal=yes)
    _on()
    body = _page(client, specialist)
    client.force_login(specialist)
    assert sorted(_listed(client)) == sorted(["Jah1", "Osa", "Ei1", "Ei2", "Tühi"])
    assert sorted(_listed(client, naita="tulemusega")) == ["Ei1", "Ei2", "Jah1", "Osa"]
    assert _listed(client, naita="tulemuseta") == ["Tühi"]
    assert _listed(client, tulemus=Verdict.YES) == ["Jah1"]
    assert sorted(_listed(client, tulemus=Verdict.NO)) == ["Ei1", "Ei2"]
    # The list shows the lawyer's mark and the evidence of the place they chose.
    listed = client.get(reverse("reporting:proposal_rows"), YEAR_2026).content.decode()
    assert "<td>Jah</td>" in listed and f"<td>{EvidenceLevel.DIRECT.label}</td>" in listed
    # Each number on the page links to a list of exactly that many rows.
    block = body[body.index(TITLE) :]
    for href, count in re.findall(
        r'<a(?: class="statsuccess__value")? href="(/statistika/ettepanekud/[^"]+)">(\d+)</a>',
        block,
    ):
        listed = client.get(href.replace("&amp;", "&")).content.decode()
        assert len(re.findall(r'#ai-outcomes">[^<]+</a></td>', listed)) == int(count), href
    # Every row opens the Teema's «AI» tab at the outcomes.
    listed = client.get(reverse("reporting:proposal_rows"), YEAR_2026).content.decode()
    url = reverse("matters:matter_ai", kwargs={"pk": yes.matter_id}) + "#ai-outcomes"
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


# -- not in the other tools' figures (get_koda_proposals: test_koda_proposals_tool.py) -----


def test_no_other_mcp_figure_holds_it(specialist):
    from app.mcp_server import query_data, readers
    from app.reporting.metric_catalogue import CATALOGUE

    (proposal,) = _proposals("Pikendada tähtaega")
    _outcome(proposal)
    _on()
    words = ("arvestamine", "proposal_outcome", "kodaproposal", "ettepanekud/")
    answer = json.dumps(readers.opinion_statistics(specialist, year=2026), default=str).lower()
    catalogue = json.dumps([str(key) for key in CATALOGUE]).lower()
    catalogue += json.dumps([str(d) for d in CATALOGUE.values()], default=str).lower()
    described = json.dumps(query_data.describe(), default=str).lower()
    for text in (answer, catalogue, described):
        for word in words:
            assert word not in text, word

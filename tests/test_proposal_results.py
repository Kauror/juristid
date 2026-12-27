"""A result a lawyer has confirmed and one only the AI has read, never mixed (docs/adr/0264).

Every proposal of an opinion sent since 2016 is in exactly one group: confirmed, the AI's or
unknown. Statistika's two blocks and the list behind them read the same groups; «Küsi»:
tests/test_stats_chat_proposal_outcomes.py.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import re
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.ai_helpers import ledger, outcomes, outcomes_teema, results
from app.ai_helpers.enums import Outcome, ProposalStage, Verdict
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.core.enums import Visibility
from app.documents.models import Document
from app.reporting import opinion_stats as stats
from app.reporting import opinion_views, proposal_outcomes
from app.submissions.models import Submission
from tests import factories
from tests.test_statistika_opinion_success import _read, _success
from tests.test_statistika_proposal_outcomes import YEAR_2026, _listed, _on, _outcome, _page

pytestmark = pytest.mark.django_db

YES, PARTLY, NO, OPEN = Verdict.YES, Verdict.PARTLY, Verdict.NO, ""
READS = {YES: Outcome.REFLECTED, PARTLY: Outcome.PARTIAL, NO: Outcome.NOT_REFLECTED}
#: What each proposal of `_mixed` is: a lawyer's answer, the AI's («ai:»), or neither.
AI_YES, AI_PARTLY, AI_NO = f"ai:{YES}", f"ai:{PARTLY}", f"ai:{NO}"


def _mixed(*said: str, on: Any = None, sent: dt.datetime | None = None) -> Submission:
    """An opinion that has been read, each proposal answered, read by the AI, or neither."""
    more = {"sent": sent} if sent else {}
    submission = _read(*("" if s.startswith("ai:") else s for s in said), on=on, **more)
    for proposal, answer in zip(_of(submission), said, strict=True):
        if answer.startswith("ai:"):
            _outcome(proposal, READS[Verdict(answer.removeprefix("ai:"))], official=False)
    return submission


def _of(submission: Submission) -> list[KodaProposal]:
    return list(KodaProposal.objects.filter(submission=submission).order_by("position"))


def _block(user: Any, **params: str) -> proposal_outcomes.Block:
    period = stats.parse_period(params or YEAR_2026, dt.date(2026, 12, 27))
    found = proposal_outcomes.block(user, period, lambda **p: json.dumps(p))
    assert found is not None
    return found


def _groups(block: proposal_outcomes.Block) -> tuple[int, int, int, int]:
    return block.total, block.confirmed.count, block.ai.count, block.unknown


def _parts(tally: proposal_outcomes.Tally) -> dict[str, int]:
    return {part.key: part.count for part in tally.parts if part.count}


# -- the paid helper does not follow -----------------------------------------------------


def test_counting_older_years_sends_no_older_opinion_to_the_model():
    """`SINCE_YEAR` picks what the nightly helper pays to read; the page counts by its own year."""
    from app.ai_helpers import switches
    from app.ai_helpers.enums import Helper

    assert (outcomes.SINCE_YEAR, proposal_outcomes.COUNTED_SINCE) == (2026, 2016)
    _on()
    old = _read(OPEN, sent=dt.datetime(2025, 6, 1, 10, tzinfo=dt.UTC))
    new = _read(OPEN)
    switch = switches.switch_for(Helper.OUTCOMES)
    picked = set(outcomes.opinions(switch).values_list("pk", flat=True))
    assert new.pk in picked and old.pk not in picked
    assert {p.submission_id for p in outcomes.proposals(switch)} == {new.pk}


# -- one group each --------------------------------------------------------------------


def test_every_proposal_is_in_exactly_one_group(specialist):
    _on()
    _mixed(YES, NO, AI_YES, AI_PARTLY, AI_NO, OPEN)
    block = _block(specialist)
    assert _groups(block) == (6, 2, 3, 1)
    assert [line.count for line in block.confirmed.lines] == [1, 0, 1]
    assert [line.count for line in block.ai.lines] == [1, 1, 1]
    assert [line.label for line in block.ai.lines] == ["AI: Jah", "AI: Osaliselt", "AI: Ei"]


def test_a_lawyers_answer_replaces_the_reading_and_never_adds_to_it(specialist):
    _on()
    (proposal,) = _of(_mixed(AI_YES))
    assert _groups(_block(specialist)) == (1, 0, 1, 0)
    ledger.mark(proposal, actor=factories.UserFactory(), verdict=NO, note="")
    block = _block(specialist)
    assert _groups(block) == (1, 1, 0, 0)
    assert [line.count for line in block.confirmed.lines] == [0, 0, 1]


def test_the_groups_add_up_with_merged_and_removed_proposals(specialist):
    _on()
    first = _mixed(OPEN, AI_NO, AI_YES, YES, NO)
    second = _mixed(AI_YES, AI_NO, on=first.matter)
    kept, removed_ai, _ai, removed_yes, _no = _of(first)
    merged, _other = _of(second)
    actor = factories.UserFactory()
    ledger.remove(removed_ai, actor=actor)
    ledger.remove(removed_yes, actor=actor)
    ledger.merge([kept, merged], actor=actor)
    block = _block(specialist)
    # The merged one's place is the kept one's now, and it counts once.
    assert _groups(block) == (4, 1, 3, 0)
    assert block.total == block.confirmed.count + block.ai.count + block.unknown
    success = _success(specialist)
    assert success is not None
    for tally in success.tallies:
        assert sum(part.count for part in tally.parts) == tally.total
    assert _parts(success.opinions) == {"ai-arvestati": 2}


def test_the_latest_stage_that_could_tell_is_the_reading(specialist):
    _on()
    (proposal,) = _of(_mixed(OPEN))
    _outcome(proposal, Outcome.REFLECTED, official=False, stage=ProposalStage.ADOPTED)
    _outcome(proposal, Outcome.NOT_REFLECTED, official=False, stage=ProposalStage.MINISTRY)
    assert [line.count for line in _block(specialist).ai.lines] == [1, 0, 0]
    ProposalOutcome.objects.all().delete()
    _outcome(proposal, Outcome.NOT_REFLECTED, official=False, stage=ProposalStage.MINISTRY)
    _outcome(proposal, Outcome.INSUFFICIENT, official=False, stage=ProposalStage.ADOPTED)
    assert [line.count for line in _block(specialist).ai.lines] == [0, 0, 1]


def test_a_reading_that_could_not_tell_or_was_set_aside_is_unknown(specialist):
    _on()
    unclear, aside = _of(_mixed(OPEN, OPEN))
    _outcome(unclear, Outcome.INSUFFICIENT, official=False)
    outcomes.decide(_outcome(aside), actor=factories.UserFactory(), accept=False)
    assert _groups(_block(specialist)) == (2, 0, 0, 2)


def test_the_reading_is_the_one_the_teemas_tab_offers(specialist):
    assert {str(k): str(v) for k, v in outcomes_teema.SUGGEST.items()} == {
        str(k): str(v) for k, v in results.GUESS.items()
    }
    _on()
    submission = _mixed(AI_YES, AI_NO, OPEN, AI_PARTLY, OPEN)
    kept, _no, merged, _partly, late = _of(submission)
    _outcome(merged, Outcome.NOT_REFLECTED, official=False, stage=ProposalStage.ADOPTED)
    _outcome(late, Outcome.REVERSED, official=False, stage=ProposalStage.ADOPTED)
    ledger.merge([kept, merged], actor=factories.UserFactory())
    offered = {
        item["proposal"].pk: item["suggest"]
        for group in outcomes_teema.section(specialist, submission.matter)["groups"]
        for item in group["proposals"]
    }
    period = stats.parse_period(YEAR_2026, dt.date(2026, 12, 27))
    assert {row.pk: row.guess for row in proposal_outcomes.answers(specialist, period)} == offered
    assert offered[kept.pk] == NO


def test_nothing_mocked_is_read_in_production(specialist, settings):
    _on()
    _mixed(AI_YES)
    ProposalOutcome.objects.update(mocked=True)
    assert _groups(_block(specialist)) == (1, 0, 1, 0)
    settings.APPLICATION_ENVIRONMENT = "production"
    assert _groups(_block(specialist)) == (1, 0, 0, 1)


# -- opinions and Teemad ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "part"),
    [
        ((NO, AI_YES), "ai-arvestati"),  # a confirmed «Ei» and an AI «Jah»: not confirmed
        ((YES, AI_NO), "arvestati"),  # a lawyer's «Jah» is enough on its own
        ((NO, NO), "ei"),
        ((NO, AI_NO), "ai-ei"),  # it rests on the AI, so it is the AI's
        ((AI_NO, AI_NO), "ai-ei"),
        ((AI_NO, OPEN), "teadmata"),
        ((AI_PARTLY, OPEN), "ai-arvestati"),
        ((NO, OPEN), "teadmata"),
        ((), "ettepanekuta"),
    ],
)
def test_an_opinion_is_confirmed_on_lawyers_answers_alone(specialist, said, part):
    _on()
    _mixed(*said)
    found = _success(specialist)
    assert found is not None
    for tally in found.tallies:
        assert _parts(tally) == {part: 1}
        assert sum(p.count for p in tally.parts) == tally.total == 1


ALL_RESULTS = ("arvestati", "ei", "ai-arvestati", "ai-ei", "teadmata", "ettepanekuta")


@pytest.mark.parametrize(
    ("opinions", "teema"),
    [
        (("arvestati", "ai-ei", "teadmata"), "arvestati"),
        (("ei", "ai-arvestati"), "ai-arvestati"),
        (("ei", "ai-ei"), "ai-ei"),
        (("ei", "ettepanekuta"), "ei"),
        (("ai-ei", "teadmata"), "teadmata"),
        (("ai-arvestati", "teadmata"), "ai-arvestati"),
    ],
)
def test_a_teemas_result(opinions, teema):
    assert proposal_outcomes._matter_result(opinions) == teema


def test_a_teema_is_never_confirmed_by_the_ai():
    for size in (1, 2, 3):
        for found in itertools.combinations_with_replacement(ALL_RESULTS, size):
            lawyers = ["teadmata" if r.startswith("ai-") else r for r in found]
            result = proposal_outcomes._matter_result(found)
            assert result in ALL_RESULTS
            if result in ("arvestati", "ei", "ettepanekuta"):
                assert result == proposal_outcomes._matter_result(lawyers)


# -- what the reader may not open ------------------------------------------------------------


def _from_document(proposal: KodaProposal, document: Any) -> None:
    ProposalOutcome.objects.filter(proposal=proposal).update(
        source_document=str(document.pk), source_url=f"/dokumendid/{document.pk}/"
    )


def test_a_place_in_a_restricted_document_is_left_out_with_the_rest(specialist):
    from app.core.authorization import without_restricted

    _on()
    submission = _mixed(AI_YES, AI_NO)
    first, second = _of(submission)
    document = submission.final_version.document
    _from_document(first, document)
    with without_restricted():
        assert _groups(_block(specialist)) == (2, 0, 2, 0)
    reply = Document.objects.create(
        matter=submission.matter,
        title="Ministeeriumi vastus",
        visibility_override=Visibility.RESTRICTED,
        role=document.role,
    )
    _from_document(second, reply)
    with without_restricted():
        assert _groups(_block(specialist)) == (2, 0, 1, 1)


# -- the page -----------------------------------------------------------------------------


def _words(page: str, anchor: str) -> str:
    block = page[page.index(f'aria-labelledby="{anchor}"') :].partition("</section>")[0]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", "<" + block)).strip()


def test_the_page_shows_the_approved_words(client, specialist):
    _on()
    _mixed(YES, AI_NO, OPEN)
    _mixed(AI_YES)
    page = _page(client, specialist)
    said = (
        "Kinnitatud tulemused on jurist üle vaadanud. AI tulemused ootavad veel juristi kinnitust."
    )
    proposals = _words(page, "stat-ettepanekud")
    assert proposals.endswith(
        f"{said} Ettepanekud 4 Tulemus teadmata 1 25% "
        "Juristi kinnitatud 1 Jah 1 100% Osaliselt 0 0% Ei 0 0% "
        "AI: kinnitamata 2 AI: Jah 1 50% AI: Osaliselt 0 0% AI: Ei 1 50%"
    )
    rows = (
        "Arvestati 1 Ei arvestatud 0 AI: arvestati 1 AI: ei arvestatud 0 "
        "Tulemus teadmata 0 Ettepanekuta 0"
    )
    assert _words(page, "stat-arvestamine").endswith(
        f"{said} Saadetud arvamused 2 neist arvestati 1 · AI: arvestati 1 {rows} "
        f"Teemad, mille kohta arvamus saadeti 2 neist arvestati 1 · AI: arvestati 1 {rows}"
    )
    assert "statseries--byai" in page


def test_with_nothing_from_the_ai_nothing_is_said_of_it(client, specialist):
    _on()
    _mixed(YES, OPEN)
    page = _page(client, specialist)
    for anchor in ("stat-ettepanekud", "stat-arvestamine"):
        words = _words(page, anchor)
        assert "AI" not in words and "Kinnitatud tulemused" not in words


def test_every_number_opens_the_proposals_it_counted(client, specialist):
    _on()
    submission = _mixed(YES, NO, AI_YES, AI_NO, AI_NO, OPEN)
    for proposal, text in zip(_of(submission), "abcdef", strict=True):
        KodaProposal.objects.filter(pk=proposal.pk).update(text=text)
    page = _page(client, specialist)
    assert _listed(client, naita="tulemusega") == ["a", "b"]
    assert _listed(client, naita="ai") == ["c", "d", "e"]
    assert _listed(client, naita="tulemuseta") == ["f"]
    assert _listed(client, ai=YES) == ["c"] and _listed(client, tulemus=YES) == ["a"]
    block = page[page.index('aria-labelledby="stat-ettepanekud"') :].partition("</section>")[0]
    links = re.findall(
        r'<a(?: class="statsuccess__value")? href="(/statistika/ettepanekud/[^"]+)">(\d+)</a>',
        block,
    )
    assert len(links) == 8
    for href, count in links:
        body = client.get(href.replace("&amp;", "&")).content.decode()
        assert len(re.findall(r'#ai-outcomes">[^<]+</a></td>', body)) == int(count), href
    body = client.get(reverse("reporting:proposal_rows"), YEAR_2026).content.decode()
    assert "<td>AI: Jah</td>" in body and "<td>Jah</td>" in body


def test_the_list_comes_in_pages_and_its_number_is_the_whole(client, specialist):
    _on()
    _mixed(*[AI_YES] * 30)
    _mixed(*[AI_YES] * 25, YES, OPEN)
    client.force_login(specialist)
    address = reverse("reporting:proposal_rows")

    def shown(**params: str) -> tuple[list[str], str]:
        body = client.get(address, {**YEAR_2026, **params}).content.decode()
        return re.findall(r'#ai-outcomes">([^<]+)</a></td>', body), body

    first, body = shown(ai=YES)
    assert len(first) == 50 and "AI: Jah · 55" in body and "Leht 1 / 2" in body
    links = re.findall(r'href="(\?[^"]*leht=2)"', body)
    assert links and all("ai=YES" in link and "aasta=2026" in link for link in links)
    second, body = shown(ai=YES, leht="2")
    assert len(second) == 5 and "AI: Jah · 55" in body
    assert len(shown()[0]) == 50 and len(shown(leht="2")[0]) == 7
    # Few enough for one page: no pager.
    assert 'class="pagination"' not in shown(naita="tulemusega")[1]


def test_the_page_reads_the_places_once_for_both_blocks(client, specialist):
    _on()
    first = _mixed(YES, AI_NO, OPEN)
    _mixed(AI_YES, AI_NO, on=first.matter)
    client.force_login(specialist)
    with CaptureQueriesContext(connection) as queries:
        client.get(reverse("reporting:dashboard"), YEAR_2026)
    table = ProposalOutcome._meta.db_table
    assert sum(f'FROM "{table}"' in q["sql"] for q in queries.captured_queries) == 1


def test_an_older_year_is_counted_like_any_other(client, specialist):
    _on()
    _mixed(YES, AI_NO, sent=dt.datetime(2016, 1, 1, 10, tzinfo=dt.UTC))
    block = _block(specialist, periood="aasta", aasta="2016")
    assert _groups(block) == (2, 1, 1, 0)
    assert "AI: kinnitamata" in _page(client, specialist, aasta="2016")


def test_the_page_asks_no_more_for_more_proposals(client, specialist):
    _on()

    def cost() -> int:
        _page(client, specialist)
        with CaptureQueriesContext(connection) as queries:
            _page(client, specialist)
            _listed(client)
        return len(queries)

    _mixed(YES, AI_NO, OPEN)
    few = cost()
    for _ in range(4):
        _mixed(YES, AI_NO, AI_YES, OPEN)
    assert cost() == few


# -- the views --------------------------------------------------------------------------


def test_the_views_read_the_same_blocks(specialist):
    _on()
    _mixed(YES, AI_NO)
    found = opinion_views.figures_for(specialist, YEAR_2026)
    success = opinion_views.success_block(specialist, found)
    assert success is not None and success.opinions.taken == 1

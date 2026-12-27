"""`get_koda_proposals`: single proposals with their results, for ChatGPT and «Küsi».

docs/adr/0264, amendment 27.12.2026. What «Piiratud» hides from ChatGPT is held by
tests/test_mcp_restricted_hidden.py.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pydantic import ValidationError

from app.ai_helpers import ledger
from app.ai_helpers.enums import ProposalStage, Verdict
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.mcp_server import instructions, readers, server
from app.reporting import proposal_outcomes
from tests import factories
from tests.test_proposal_results import AI_NO, AI_PARTLY, AI_YES, _block, _mixed, _of
from tests.test_statistika_proposal_outcomes import _on, _opinion

pytestmark = pytest.mark.django_db

YES, NO, OPEN = Verdict.YES, Verdict.NO, ""
NAME = "get_koda_proposals"
SPEC = next(spec for spec in server.tool_specs() if spec.name == NAME)


@pytest.fixture(autouse=True)
def _origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _ask(user: Any, **arguments: Any) -> dict[str, Any]:
    """The tool as the MCP server runs it: its own arguments, labels and output."""
    validated = SPEC.arguments.model_validate(arguments).model_dump_one_level()
    answer = SPEC.project(dict(server.read_labelled(SPEC, readers, user, validated)))
    found: dict[str, Any] = json.loads(json.dumps(answer, default=str))
    return found


def _write(submission: Any, *texts: str) -> list[KodaProposal]:
    for proposal, text in zip(_of(submission), texts, strict=True):
        KodaProposal.objects.filter(pk=proposal.pk).update(text=text)
    return _of(submission)


def test_what_did_we_ask_for_and_what_did_we_get(specialist):
    _on()
    matter = factories.MatterFactory(title="Pakendiseaduse muutmine", response_deadline=None)
    submission = _mixed(YES, AI_PARTLY, OPEN, on=matter)
    answered, read, _open = _write(submission, "Pikem üleminek", "Väiksem tasu", "Vähem aruandeid")
    place = ProposalOutcome.objects.get(proposal=read)
    ProposalOutcome.objects.filter(pk=place.pk).update(
        quote="Tasu on 10 eurot.",
        explanation="Tasu vähenes osaliselt.",
        source_title="Vastuvõetud seadus",
        source_url="https://www.riigiteataja.ee/akt/1",
        stage=ProposalStage.ADOPTED,
    )
    result = _ask(specialist, words="pakendi")
    assert [(p["proposal"], p["result"], p["basis"]) for p in result["proposals"]] == [
        ("Pikem üleminek", "Jah", "confirmed"),
        ("Väiksem tasu", "AI: Osaliselt", "ai"),
        ("Vähem aruandeid", "Tulemus teadmata", "unknown"),
    ]
    first, second, third = result["proposals"]
    assert first["source"] is None and third["source"] is None  # nobody chose or found a place
    assert second["source"] == {
        "source_title": "Vastuvõetud seadus",
        "stage": "Vastuvõetud õigusakt",
        "passage": "Tasu on 10 eurot.",
        "explanation": "Tasu vähenes osaliselt.",
        "evidence": "Sisuline kokkulangevus",
        "url": "https://www.riigiteataja.ee/akt/1",
    }
    assert second["matter"]["title"] == "Pakendiseaduse muutmine"
    assert second["matter"]["url"].startswith("https://juristid.example.test/")
    assert second["opinion"]["id"] == f"sub:{submission.pk}"
    assert second["opinion"]["sent"] == "2026-06-01"
    assert result["totals"] == {
        "total": 3,
        "confirmed": {"total": 1, "yes": 1, "partly": 0, "no": 0},
        "ai_unconfirmed": {"total": 1, "yes": 0, "partly": 1, "no": 0},
        "result_unknown": 1,
    }
    assert result["disclaimer"] == proposal_outcomes.standing(confirmed=1, by_ai=1, unknown=1)
    assert answered.text == "Pikem üleminek"


def test_the_source_a_lawyer_chose_is_the_confirmed_ones(specialist):
    _on()
    (proposal,) = _of(_mixed(AI_YES))
    actor = factories.UserFactory(display_name="Mari Maasikas")
    ledger.mark(proposal, actor=actor, verdict=YES, note="Minu märkus")
    place = ProposalOutcome.objects.get()
    ledger.choose_source(place, actor=actor, proposal=proposal)
    document = proposal.submission.final_version.document
    ProposalOutcome.objects.update(
        source_document=str(document.pk), source_url=f"/dokumendid/{document.pk}/"
    )
    result = _ask(specialist)
    (item,) = result["proposals"]
    assert (item["result"], item["basis"]) == ("Jah", "confirmed")
    assert item["source"]["url"] == f"https://juristid.example.test/dokumendid/{document.pk}/"
    # Never who answered, nor what they noted.
    sent = json.dumps(result, ensure_ascii=False)
    assert "Mari Maasikas" not in sent and "Minu märkus" not in sent


def test_the_corrected_words_are_given_and_correcting_confirms_nothing(specialist):
    _on()
    (proposal,) = _of(_mixed(AI_YES))
    ledger.edit(proposal, actor=factories.UserFactory(), text="Juristi sõnastus")
    ProposalOutcome.objects.update(explanation="Juristi selgitus")
    (item,) = _ask(specialist)["proposals"]
    assert (item["proposal"], item["source"]["explanation"]) == (
        "Juristi sõnastus",
        "Juristi selgitus",
    )
    assert (item["result"], item["basis"]) == ("AI: Jah", "ai")


def test_the_totals_are_statistikas(specialist):
    _on()
    first = _mixed(YES, NO, AI_YES, AI_NO, OPEN)
    _mixed(AI_PARTLY, OPEN)
    kept, *_rest, last = _of(first)
    ledger.merge([kept, last], actor=factories.UserFactory())
    totals = _ask(specialist, year=2026)["totals"]
    block = _block(specialist)
    assert (
        totals["total"],
        totals["confirmed"]["total"],
        totals["ai_unconfirmed"]["total"],
        totals["result_unknown"],
    ) == (block.total, block.confirmed.count, block.ai.count, block.unknown)


@pytest.mark.parametrize(
    ("asked", "texts"),
    [
        ({"result": "yes"}, ["a", "c"]),
        ({"result": "yes", "basis": "confirmed"}, ["a"]),
        ({"basis": "ai"}, ["c", "d"]),
        ({"basis": "unknown"}, ["e"]),
        ({"result": "partly"}, []),
    ],
)
def test_the_filters(specialist, asked, texts):
    _on()
    _write(_mixed(YES, NO, AI_YES, AI_NO, OPEN), *"abcde")
    result = _ask(specialist, **asked)
    assert [p["proposal"] for p in result["proposals"]] == texts
    assert result["totals"]["total"] == len(texts)


def test_words_and_the_period_narrow_it(specialist):
    _on()
    _write(_mixed(OPEN, OPEN), "Vähendada aktsiisi", "Pikendada tähtaega")
    _write(_mixed(YES, sent=dt.datetime(2017, 3, 1, 10, tzinfo=dt.UTC)), "Vana aktsiisi ettepanek")
    found = _ask(specialist, words="aktsiis")
    assert [p["proposal"] for p in found["proposals"]] == [
        "Vähendada aktsiisi",
        "Vana aktsiisi ettepanek",  # with no period: every year since 2016
    ]
    assert found["period"]["from"] == "2016-01-01"
    old = _ask(specialist, year=2017)
    assert [p["proposal"] for p in old["proposals"]] == ["Vana aktsiisi ettepanek"]


def test_a_missing_teema_is_not_one_where_nothing_was_asked_for(specialist):
    _on()
    submission = _opinion()
    result = _ask(specialist, matter=str(submission.matter_id))
    assert result["opinions_of_the_matter"] == {"opinions_sent": 1, "opinions_read": 0}
    assert result["proposals"] == [] and "does not mean koda asked for nothing" in result["note"]
    for text in (
        SPEC.description,
        instructions.INSTRUCTIONS,
        instructions.ANONYMOUS_INSTRUCTIONS,
    ):
        assert "been read" in " ".join(text.split())


def test_before_2016_nothing_is_counted_and_no_zero_is_given(specialist):
    _on()
    _mixed(YES, sent=dt.datetime(2015, 6, 1, 10, tzinfo=dt.UTC))
    result = _ask(specialist, year=2015)
    assert result["status"] == "not_counted" and "never say 0" in result["note"]
    assert "totals" not in result and "disclaimer" not in result


def test_only_while_the_helper_is_on_for_the_whole_department(specialist):
    submission = _mixed(YES)
    assert _ask(specialist)["status"] == "not_available"
    _on(matters=[submission.matter])
    assert _ask(specialist)["status"] == "not_available"


def test_it_is_never_one_lawyers_and_refuses_what_it_cannot_read(specialist):
    _on()
    with pytest.raises(ValidationError):
        _ask(specialist, lawyer="Mari")
    with pytest.raises(readers.NotFound):
        _ask(specialist, matter="2026_99999")
    inactive = factories.UserFactory(is_active=False)
    with pytest.raises(readers.NotFound):
        readers.koda_proposals(inactive)


def test_pages_and_a_cost_that_does_not_grow(specialist):
    _on()
    _mixed(YES, AI_YES, OPEN)

    def cost() -> int:
        with CaptureQueriesContext(connection) as queries:
            _ask(specialist)
        return len(queries)

    few = cost()
    for _ in range(4):
        _mixed(*[AI_NO] * 5)
    assert cost() == few
    first, second = _ask(specialist), _ask(specialist, page=2)
    assert (len(first["proposals"]), first["has_more"]) == (20, True)
    assert (len(second["proposals"]), second["has_more"]) == (3, False)
    assert first["totals"] == second["totals"] and first["totals"]["total"] == 23

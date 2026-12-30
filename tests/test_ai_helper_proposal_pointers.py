"""What the model is asked about koda's proposals, after the owner's check (20.12.2026).

The listing lists each ask once and points a repeat to the earlier proposal (`repeats`), which
the Teema's «AI» tab shows as «Võimalik kordus» with a one-click «Ühenda»; nothing is merged by
itself. The outcome tasks give a block answer only to the proposals it addresses, word a
provision that is gone as «Sätet hilisemas tekstis ei ole.», and ask one reason per place.
`relist_proposals` forgets the listing of untouched opinions only. Every request goes to a
fake client.
"""

from __future__ import annotations

import datetime as dt
import json
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.urls import reverse

from app.ai_helpers import ledger, outcomes, proposal_listing, runner
from app.ai_helpers.enums import POSITIONS_CHECK, Helper, ProposalStage, ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome, StageCheck
from app.riigikogu.models import Bill
from app.submissions.models import Submission
from tests import factories
from tests.test_ai_helper_koda_said import _sent
from tests.test_ai_helper_proposal_listing import FIRST, SECOND, TEXT, _on
from tests.test_register_ai_call_characterization import FakeClient, response

pytestmark = pytest.mark.django_db


def _client(*rows: dict[str, Any]) -> FakeClient:
    return FakeClient(lambda request: response(json.dumps({"items": list(rows)})))


def _row(text: str, quote: str, same_as: Any = 0) -> dict[str, Any]:
    return {"text": text, "provision": "", "quote": quote, "same_as": same_as}


def _run(model: Any) -> runner.Result:
    result = runner.Result(Helper.OUTCOMES)
    proposal_listing.step(_on(), 20, False, model, result)
    return result


def test_the_listing_asks_for_each_ask_once_and_the_ask_itself():
    _sent(TEXT)
    client = _client(_row("Jätta § 3 välja.", FIRST))
    _run(client)
    (request,) = client.requests
    system = str(request["system"])
    for words in ("List each ask ONCE", "not the reasoning", "fallback", "`same_as`"):
        assert words in system
    schema = json.dumps(request, default=str)
    assert '"same_as"' in schema


def test_a_repeat_points_to_the_earlier_proposal_and_nothing_is_merged():
    _sent(TEXT)
    _run(
        _client(
            _row("Jätta § 3 välja.", FIRST),
            _row("Pikendada tähtaega.", SECOND, 0),
            _row("Kokkuvõttes: jätta § 3 välja.", FIRST, 1),
            _row("Ise endale.", SECOND, 4),  # itself or later: ignored
            _row("Vigane.", SECOND, "kaks"),
        )
    )
    first, second, repeat, itself, broken = KodaProposal.objects.order_by("position")
    assert repeat.repeats == first
    assert first.repeats is None and second.repeats is None
    assert itself.repeats is None and broken.repeats is None
    assert all(p.status == ProposalStatus.ACCEPTED for p in (first, repeat))


def test_the_tab_shows_a_possible_repeat_with_a_one_click_merge(client, specialist):
    _on()
    submission = _sent(TEXT, owner=specialist, is_open=True)
    _run(_client(_row("Jätta § 3 välja.", FIRST), _row("Kokkuvõttes sama.", FIRST, 1)))
    first, repeat = KodaProposal.objects.order_by("position")
    client.force_login(specialist)
    tab = reverse("matters:matter_ai", kwargs={"pk": submission.matter_id})
    section = client.get(tab).content.decode().split('id="ai-outcomes"', 1)[1]
    assert "Võimalik kordus: Jätta § 3 välja." in section
    assert section.count(f'name="koos" value="{first.pk}"') == 2  # the tick and the merge
    decide = reverse(
        "matters:matter_ai_decide_key",
        kwargs={"pk": submission.matter_id, "helper": "ettepanek"},
    )
    answer = client.post(decide, {"otsus": "uhenda", "koos": [str(repeat.pk), str(first.pk)]})
    assert answer.status_code == 302
    repeat.refresh_from_db()
    assert repeat.merged_into == first and repeat.status == ProposalStatus.DISMISSED
    section = client.get(tab).content.decode().split('id="ai-outcomes"', 1)[1]
    assert "Võimalik kordus" not in section.split("Eemaldatud", 1)[0]


def test_the_outcome_tasks_answer_per_proposal_and_give_one_reason():
    assert "only to a proposal whose own ask the answer's words address" in outcomes.OFFICIAL_TASK
    assert "give INSUFFICIENT" in outcomes.OFFICIAL_TASK
    assert "«Sätet hilisemas tekstis ei ole.»" in outcomes.TEXT_TASK
    for task in (outcomes.OFFICIAL_TASK, outcomes.TEXT_TASK):
        assert "ONE short sentence in Estonian" in task


def _listed(text: str = TEXT, **matter: Any) -> tuple[Submission, list[KodaProposal]]:
    _on()
    submission = _sent(text, **matter)
    Submission.objects.filter(pk=submission.pk).update(
        sent_at=dt.datetime(2026, 6, 1, tzinfo=dt.UTC)
    )
    _run(_client(_row("Jätta § 3 välja.", FIRST), _row("Pikendada tähtaega.", SECOND)))
    return submission, list(KodaProposal.objects.filter(submission=submission))


def _relist(*args: str) -> dict[str, Any]:
    out = StringIO()
    call_command("relist_proposals", *args, stdout=out)
    return dict(json.loads(out.getvalue()))


def test_relisting_only_counts_without_apply_and_leaves_touched_opinions_alone():
    untouched, proposals = _listed()
    marked, (one, _two) = _listed()
    removed, (three, _four) = _listed()
    chosen, (five, _six) = _listed()
    actor = factories.UserFactory()
    ledger.mark(one, actor=actor, verdict=Verdict.NO, note="")
    ledger.remove(three, actor=actor)
    row, _ = outcomes.record(
        five,
        stage=ProposalStage.MINISTRY,
        outcome="REFLECTED",
        evidence_level="DIRECT",
        official=True,
        quote="Arvestatud.",
        evidence=outcomes.Evidence(
            outcomes.analysis.Source(document="t", text="Arvestatud.", digest="d", label="T")
        ),
    )
    outcomes.decide(row, actor=actor, accept=False)
    bill = Bill.objects.create(uuid="11111111-1111-1111-1111-111111111111", mark=1, title="x")
    outcomes.mark_checked(bill, ProposalStage.MINISTRY)
    ProposalOutcome.objects.create(
        proposal=proposals[0],
        stage=ProposalStage.SUBMITTED,
        outcome="REFLECTED",
        evidence_level="ALIGNMENT",
        quote="q",
    )

    counted = _relist()
    assert counted == {"since": "2026-01-01", "candidates": 1}
    assert KodaProposal.objects.filter(submission=untouched).count() == 2

    done = _relist("--apply")["done"]
    assert done["opinions"] == 1 and done["proposals"] == 2 and done["outcomes"] == 1
    assert done["listings"] == 1
    assert not KodaProposal.objects.filter(submission=untouched).exists()
    assert not OpinionListing.objects.filter(submission=untouched).exists()
    for kept in (marked, removed, chosen):
        assert KodaProposal.objects.filter(submission=kept).count() == 2
    # A bill none of the re-listed Teemad follows keeps its place in the queue.
    assert StageCheck.objects.filter(bill=bill).exists() and done["stage_checks"] == 0
    # The next night lists it again.
    assert untouched in proposal_listing.eligible(_on())


def _follow(matter: Any, bill: Bill) -> None:
    from app.register_watch.models import TargetOrigin, WatchSource, WatchTarget

    WatchTarget.objects.create(
        matter=matter,
        source=WatchSource.RIIGIKOGU,
        identifier=str(bill.uuid),
        label=f"{bill.mark} SE",
        origin=TargetOrigin.TITLE,
    )


def test_relisting_keeps_the_queue_place_of_a_bill_a_touched_teema_follows():
    untouched, _ = _listed()
    marked, (one, _two) = _listed()
    ledger.mark(one, actor=factories.UserFactory(), verdict=Verdict.YES, note="")
    shared = Bill.objects.create(uuid="22222222-2222-2222-2222-222222222222", mark=2, title="a")
    own = Bill.objects.create(uuid="33333333-3333-3333-3333-333333333333", mark=3, title="b")
    _follow(untouched.matter, shared)
    _follow(untouched.matter, own)
    _follow(marked.matter, shared)
    for bill in (shared, own):
        outcomes.mark_checked(bill, ProposalStage.MINISTRY)
    outcomes.mark_checked(own, POSITIONS_CHECK)  # another helper's turn: not the listing's
    done = _relist("--apply")["done"]
    assert done["opinions"] == 1 and done["stage_checks"] == 1
    assert StageCheck.objects.filter(bill=shared).exists()
    assert [c.stage for c in StageCheck.objects.filter(bill=own)] == [POSITIONS_CHECK]

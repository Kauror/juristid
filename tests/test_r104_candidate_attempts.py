"""r104 INTB-14: a sweep candidate is asked about at most three times, then waits for a person.

Owner decision of 30.11.2026 (alternative 1). `candidates_ai.judge_unjudged` sent every NEW,
UNJUDGED candidate with a `match_key` on every sweep, unbounded. Now:

* a request that left a candidate unjudged — omitted, answered unusably, failed, cut off —
  counts one attempt on it; after `MAX_ATTEMPTS` (3) it is not sent again;
* a request never made (the step's time was spent, ADR 0231) is no attempt;
* a candidate the answer judged, or a person decided meanwhile, is not counted;
* the spent candidate stays on the list «Hindamata» and says so; the department head sees
  «Hinda uuesti» once: it resets the counter, stamps who and when, and is refused a second
  time or for a candidate that is judged or still has attempts;
* nothing is classified by the press: the strength stays «Hindamata» until a model answer.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.urls import reverse

from app.register_watch import candidates, candidates_ai
from app.register_watch.models import CandidateStatus, Strength, TopicCandidate
from tests import factories
from tests.refusals import refused
from tests.test_new_topics import FakeClient, _candidate, _signed_in

pytestmark = pytest.mark.django_db


class OmittingClient(FakeClient):
    """Answers every draft except those whose id it was told to leave out."""

    def __init__(self, omit: set[str], strength: str = "STRONG"):
        super().__init__(strength)
        self.omit = omit

    def _create(self, **request):
        self.sent.append(request)
        prompt = request["messages"][0]["content"]
        drafts = json.loads(prompt.split("New drafts:\n", 1)[1])
        items = [
            {"id": d["id"], "strength": self.strength, "reason": "Puudutab.", "related": None}
            for d in drafts
            if d["id"] not in self.omit
        ]
        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            content=[SimpleNamespace(type="text", text=json.dumps({"items": items}))],
        )

    def ids_sent(self, n: int) -> set[str]:
        prompt = self.sent[n]["messages"][0]["content"]
        return {d["id"] for d in json.loads(prompt.split("New drafts:\n", 1)[1])}


class FailingClient(FakeClient):
    def _create(self, **request):
        self.sent.append(request)
        raise RuntimeError("model down")


def night(client) -> int:
    return candidates_ai.judge_unjudged(candidates_ai.Usage(), client=client)


@override_settings(REGISTER_SWEEP_AI=True)
def test_an_omitted_candidate_is_asked_three_times_and_not_a_fourth():
    """Regression: INTB-14 — model omitting one id three nights -> no fourth request."""
    left_out = _candidate("Tulumaksuseaduse muutmise seaduse eelnõu")
    client = OmittingClient({str(left_out.pk)})

    for n in range(3):
        _candidate(f"Eelnõu number {n} muutmise seaduse eelnõu")
        night(client)
        assert str(left_out.pk) in client.ids_sent(n)

    left_out.refresh_from_db()
    assert left_out.ai_attempts == candidates_ai.MAX_ATTEMPTS
    assert left_out.strength == Strength.UNJUDGED
    assert candidates.judging_exhausted(left_out)

    sent_before = len(client.sent)
    assert night(client) == 0
    assert len(client.sent) == sent_before  # nothing left to ask: no request at all
    left_out.refresh_from_db()
    assert left_out.ai_attempts == candidates_ai.MAX_ATTEMPTS
    assert left_out.status == CandidateStatus.NEW


@override_settings(REGISTER_SWEEP_AI=True)
def test_a_failed_request_counts_and_a_judged_candidate_is_not_counted():
    failing = _candidate()
    night(FailingClient())
    failing.refresh_from_db()
    assert (failing.ai_attempts, failing.strength) == (1, Strength.UNJUDGED)

    night(FakeClient("POSSIBLE"))
    failing.refresh_from_db()
    assert failing.strength == Strength.POSSIBLE
    assert failing.ai_attempts == 1  # judged by the answer: no attempt counted


@override_settings(REGISTER_SWEEP_AI=True)
def test_no_request_made_is_no_attempt(monkeypatch):
    from app.register_watch import ai_call

    candidate = _candidate()
    monkeypatch.setattr(
        ai_call,
        "call_items",
        lambda **_kwargs: ai_call.Failure("request", ai_call.OUT_OF_TIME),
    )
    night(FakeClient())
    candidate.refresh_from_db()
    assert candidate.ai_attempts == 0


@override_settings(REGISTER_SWEEP_AI=True)
def test_the_head_retries_once_and_the_next_night_asks_again(department_head):
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)

    candidates.retry_judging(candidate, actor=department_head)

    candidate.refresh_from_db()
    assert candidate.ai_attempts == 0
    assert candidate.ai_retry_by == department_head and candidate.ai_retry_at is not None
    assert candidate.strength == Strength.UNJUDGED  # nothing classified by the press
    client = OmittingClient({str(candidate.pk)})
    night(client)
    assert str(candidate.pk) in client.ids_sent(0)


def test_a_second_retry_is_refused(department_head):
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    candidates.retry_judging(candidate, actor=department_head)
    TopicCandidate.objects.filter(pk=candidate.pk).update(ai_attempts=candidates_ai.MAX_ATTEMPTS)

    with refused(candidates.RETRY_ALREADY_USED):
        candidates.retry_judging(candidate, actor=department_head)


def test_a_retry_is_refused_while_attempts_remain_or_a_verdict_exists(department_head):
    fresh = _candidate()
    judged = _candidate(
        "Kaubamärgiseaduse muutmise seaduse eelnõu",
        ai_attempts=candidates_ai.MAX_ATTEMPTS,
        strength=Strength.WEAK,
    )
    for candidate in (fresh, judged):
        with refused(candidates.RETRY_NOT_EXHAUSTED):
            candidates.retry_judging(candidate, actor=department_head)
        candidate.refresh_from_db()
        assert candidate.ai_retry_at is None


def test_a_decided_candidate_cannot_be_retried(department_head):
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    candidates.dismiss(candidate, actor=department_head)

    with refused(candidates.ALREADY_DECIDED):
        candidates.retry_judging(candidate, actor=department_head)


def test_the_list_shows_hindamata_and_offers_the_retry_once(department_head):
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    client = _signed_in(department_head)
    url = reverse("register_watch:candidates")

    body = client.get(url).content.decode()
    assert "Hindamata" in body
    assert "Mudel ei hinnanud seda 3 katsega." in body
    assert 'value="hinda"' in body

    response = client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "hinda"},
    )
    assert response.status_code == 302
    candidate.refresh_from_db()
    assert candidate.ai_attempts == 0 and candidate.ai_retry_by == department_head
    assert candidate.status == CandidateStatus.NEW

    TopicCandidate.objects.filter(pk=candidate.pk).update(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    body = client.get(url).content.decode()
    assert "Uuesti hindamiseks saadetud" in body
    assert 'value="hinda"' not in body


def test_a_reader_without_the_decision_right_gets_no_retry(reader):
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    response = _signed_in(reader).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "hinda"},
    )
    assert response.status_code in (403, 404)
    candidate.refresh_from_db()
    assert candidate.ai_attempts == candidates_ai.MAX_ATTEMPTS and candidate.ai_retry_at is None


def test_a_specialist_on_a_hidden_list_gets_no_retry():
    specialist = factories.UserFactory()
    candidate = _candidate(ai_attempts=candidates_ai.MAX_ATTEMPTS)
    response = _signed_in(specialist).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "hinda"},
    )
    assert response.status_code == 404
    candidate.refresh_from_db()
    assert candidate.ai_retry_at is None

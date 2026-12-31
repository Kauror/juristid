"""A bill's finished analysis stands until a newer one is finished; the step's time."""

from __future__ import annotations

import uuid

import pytest

from app.ai_helpers import bill_changes, positions
from app.ai_usage.models import AiOperation, Outcome
from app.register_watch import ai_call
from app.register_watch.sources import http
from app.riigikogu import analysis
from app.riigikogu.enums import AnalysisStatus, AnalysisType
from app.riigikogu.models import Analysis, Bill
from tests.test_register_ai_call_characterization import FakeClient

pytestmark = pytest.mark.django_db


def _sources(name):
    return [analysis.Source(document=name, text=f"Tekst {name}", digest=name, label="")]


def _fail(prompt):
    raise RuntimeError("boom")


@pytest.mark.parametrize(
    ("kind", "answer", "latest"),
    [
        (AnalysisType.VERSION_CHANGES, {"changes": []}, bill_changes.latest),
        (AnalysisType.POSITIONS, {"issues": []}, positions.latest),
    ],
)
def test_a_failed_new_analysis_leaves_the_earlier_one(kind, answer, latest):
    bill = Bill.objects.create(uuid=uuid.uuid4(), mark=1, type_code="SE", membership=15, title="X")

    def ask(name, respond):
        model = analysis.MockModel(respond)
        return analysis.run(kind, _sources(name), bill=bill, model=model, authorised=True)

    first = ask("a", lambda prompt: answer)
    assert ask("b", _fail).status == AnalysisStatus.FAILED
    first.refresh_from_db()
    assert first.status == AnalysisStatus.DONE and latest(bill) == first

    second = ask("b", lambda prompt: answer)
    first.refresh_from_db()
    assert second.status == AnalysisStatus.DONE and latest(bill) == second
    assert first.status == AnalysisStatus.SUPERSEDED


def _ask_real(monkeypatch, client, left):
    monkeypatch.setattr(http, "remaining", lambda: left)
    monkeypatch.setattr(ai_call, "make_client", lambda timeout, rec=None: client)
    model = analysis.AnthropicModel(service="ai_helper_bill_changes", authorised=True)
    return analysis.run(AnalysisType.VERSION_CHANGES, _sources("a"), model=model, authorised=True)


def test_no_request_starts_once_the_steps_time_is_spent(monkeypatch):
    client = FakeClient(fail=RuntimeError("boom"))
    row = _ask_real(monkeypatch, client, 0.0)
    assert client.requests == [] and (row.status, row.attempts) == (AnalysisStatus.FAILED, 0)
    assert AiOperation.objects.get().outcome == Outcome.SKIPPED_NO_TIME


def test_an_interrupted_request_is_recorded_as_interrupted(monkeypatch):
    def stop(request):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _ask_real(monkeypatch, FakeClient(stop), 100.0)
    assert AiOperation.objects.get().outcome == Outcome.INTERRUPTED
    assert not Analysis.objects.filter(status=AnalysisStatus.DONE).exists()


def test_a_long_answer_has_the_room_and_the_time_it_needs(monkeypatch):
    client, timeouts = FakeClient(fail=RuntimeError("boom")), []
    monkeypatch.setattr(http, "remaining", lambda: None)
    monkeypatch.setattr(
        ai_call, "make_client", lambda timeout, rec=None: timeouts.append(timeout) or client
    )
    model = analysis.AnthropicModel(service="ai_helper_positions", authorised=True)
    analysis.run(AnalysisType.VERSION_CHANGES, _sources("a"), model=model, authorised=True)
    [request] = client.requests
    assert request["max_tokens"] == analysis.MAX_TOKENS > 8_000
    assert timeouts == [analysis.TIMEOUT] and analysis.TIMEOUT > ai_call.SWEEP_TIMEOUT

"""«Käivita kohe» has the model key and stands outside the night's limit (ADR 0255, 24.12.2026)."""

from __future__ import annotations

import datetime as dt
import functools
import json
import logging
from decimal import Decimal

import httpx2 as httpx
import pytest
from django.urls import reverse
from django.utils import timezone

from app.ai_helpers import runner, spend
from app.ai_helpers.enums import Helper, ListingState
from app.ai_helpers.models import HelperSwitch, PastPositions
from app.ai_usage import report
from app.ai_usage.models import AiAttempt, AiOperation
from app.register_watch import ai_call
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.test_ai_helper_bill_changes import _pick
from tests.test_ai_helper_bill_changes import bill as bill
from tests.test_ai_helper_bill_changes import riigikogu as riigikogu
from tests.test_ai_helper_past_positions import _decide_url, _on, _pair
from tests.test_ai_usage_real_sdk import Script, _message, ok, status

pytestmark = pytest.mark.django_db

KEY = "sk-test-not-a-real-key"
FAILED = "Ebaõnnestus."


@pytest.fixture
def web(settings, monkeypatch, tmp_path):
    """The web process: no key in its environment, the key's file beside it."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    file = tmp_path / "register-watch.env"
    file.write_text(f"LIMESURVEY_PASSWORD=other-secret\nANTHROPIC_API_KEY={KEY}\n", "utf-8")
    settings.STATS_CHAT_KEY_FILE = str(file)
    return settings


def _provider(monkeypatch, *answers) -> list[httpx.Request]:
    """The real SDK over a scripted transport; returns the requests that reached it."""
    import anthropic

    script, seen = Script(list(answers)), []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return script(request)

    monkeypatch.setattr(
        anthropic,
        "DefaultHttpxClient",
        functools.partial(anthropic.DefaultHttpxClient, transport=httpx.MockTransport(handle)),
    )
    return seen


def _press(client, user, matter):
    client.force_login(user)
    return client.post(_decide_url(matter), {"otsus": "kaivita"}, follow=True).content.decode()


def _errors(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


def test_the_teemas_button_asks_with_the_mounted_key(client, specialist, web, monkeypatch, caplog):
    current, _earlier = _pair(specialist)
    _on()
    seen = _provider(monkeypatch, ok())
    assert FAILED not in _press(client, specialist, current)
    assert [r.headers["authorization"] for r in seen] == [f"Bearer {KEY}"]
    assert PastPositions.objects.get(matter=current).status == ListingState.DONE
    operation = AiOperation.objects.get()
    assert operation.run_ref == ai_call.BUTTON_RUN and operation.attempts.count() == 1
    assert _errors(caplog) == []


def test_the_haldus_button_asks_with_the_mounted_key(client, specialist, web, monkeypatch):
    _pair(specialist)
    apply_admin_gate(web)
    _on()
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    seen = _provider(monkeypatch, *[ok() for _ in range(runner.NOW_LIMIT)])
    client.post(reverse("haldus:ai_helpers_run", kwargs={"helper": Helper.PAST_POSITIONS}))
    assert seen and {r.headers["authorization"] for r in seen} == {f"Bearer {KEY}"}
    assert set(AiOperation.objects.values_list("run_ref", flat=True)) == {ai_call.BUTTON_RUN}


def test_without_a_key_nothing_is_sent_and_the_log_says_why(
    client, specialist, web, monkeypatch, caplog, tmp_path
):
    web.STATS_CHAT_KEY_FILE = str(tmp_path / "missing.env")
    current, _earlier = _pair(specialist)
    _on()
    seen = _provider(monkeypatch, ok())
    assert FAILED in _press(client, specialist, current)
    assert seen == []
    assert _errors(caplog) == ["kaivita kohe: ai_helper_past_positions failed: NoModelKey"]


def test_a_refused_request_is_logged_by_its_type_only(client, specialist, web, monkeypatch, caplog):
    current, _earlier = _pair(specialist)
    _on()
    _provider(monkeypatch, status(401))
    assert FAILED in _press(client, specialist, current)
    assert _errors(caplog) == [
        "kaivita kohe: ai_helper_past_positions failed: AuthenticationError 401"
    ]
    assert KEY not in caplog.text and "BODY-TEXT" not in caplog.text


def test_a_helper_that_is_off_writes_no_error(client, web, caplog):
    apply_admin_gate(web)
    HelperSwitch.objects.update(enabled=False)
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    client.post(reverse("haldus:ai_helpers_run", kwargs={"helper": Helper.PAST_POSITIONS}))
    assert _errors(caplog) == [] and not AiOperation.objects.exists()


def test_a_nightly_failure_and_a_night_out_of_time_write_no_error(web, monkeypatch, caplog):
    """The night's own result reports those; and the night uses its environment's key."""
    from app.register_watch.sources import http

    seen = _provider(monkeypatch, ok())
    ask = functools.partial(
        ai_call.call_items,
        setting="AI_HELPERS_MODEL",
        system="s",
        prompt=lambda: "p",
        schema={"type": "object"},
        max_tokens=10,
        timeout=5.0,
        key=lambda row: row["id"],
        service="ai_helper_valdkond",
    )
    assert isinstance(ask(usage=ai_call.Usage()), ai_call.Failure)  # no key in the environment
    with ai_call.by_button():
        monkeypatch.setattr(http, "remaining", lambda: 0.0)
        late = ask(usage=ai_call.Usage())
    assert isinstance(late, ai_call.Failure) and late.reason == ai_call.OUT_OF_TIME
    assert seen == [] and _errors(caplog) == []


def test_the_button_takes_nothing_from_the_nights_limit(settings, monkeypatch):
    monkeypatch.setattr(report, "attempt_cost", lambda book, a: report.Cost(Decimal("2.00")))
    settings.AI_HELPERS_NIGHT_EUR, settings.AI_HELPERS_NIGHT_REQUESTS = "3", 2
    started = timezone.now() - dt.timedelta(hours=1)

    def request(run_ref: str) -> None:
        operation = AiOperation.objects.create(
            service="ai_helper_past_positions",
            requested_model="claude-opus-5-5",
            started_at=started,
            outcome="SUCCEEDED",
            run_ref=run_ref,
        )
        AiAttempt.objects.create(
            operation=operation,
            sequence=1,
            started_at=started,
            outcome="SUCCEEDED",
            requested_model="claude-opus-5-5",
        )

    for _ in range(5):
        request(ai_call.BUTTON_RUN)
    assert spend.spent() == spend.Spent(0, Decimal(0), 0)
    assert spend.Gate().allows()
    request("")
    request("")
    assert spend.spent().requests == 2
    assert not spend.Gate().allows()


def test_the_button_runs_when_the_nights_limit_is_full(client, specialist, web, monkeypatch):
    web.AI_HELPERS_NIGHT_REQUESTS = 0
    current, _earlier = _pair(specialist)
    _on()
    seen = _provider(monkeypatch, ok())
    assert FAILED not in _press(client, specialist, current)
    assert len(seen) == 1


# -- the document helpers ask through `riigikogu.analysis.AnthropicModel`, not `call_items` ------


def _press_bill_changes(client, settings, bill) -> str:
    apply_admin_gate(settings)
    _pick(bill)
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    url = reverse("haldus:ai_helpers_run", kwargs={"helper": Helper.BILL_CHANGES})
    answer = client.post(url, follow=True)
    assert answer.status_code == 200
    return answer.content.decode()


def _changes(request: httpx.Request) -> httpx.Response:
    text = json.dumps({"changes": [{"provision": "§ 2.", "explanation": "Tähtaeg lüheneb."}]})
    return httpx.Response(200, json={**_message(), "content": [{"type": "text", "text": text}]})


def test_a_document_helper_asks_with_the_mounted_key(
    client,
    web,
    monkeypatch,
    caplog,
    bill,
    riigikogu,
):
    seen = _provider(monkeypatch, _changes)
    page = _press_bill_changes(client, web, bill)
    assert "saadeti mudelile 1, uusi ettepanekuid 1" in page
    assert [r.headers["authorization"] for r in seen] == [f"Bearer {KEY}"]
    assert AiOperation.objects.get().run_ref == ai_call.BUTTON_RUN
    assert _errors(caplog) == []


@pytest.mark.parametrize("key_there", [True, False])
def test_a_document_helpers_failure_is_counted_on_the_page_and_logged(
    client,
    web,
    monkeypatch,
    caplog,
    tmp_path,
    bill,
    riigikogu,
    key_there,
):
    if not key_there:
        web.STATS_CHAT_KEY_FILE = str(tmp_path / "missing.env")
    seen = _provider(monkeypatch, status(401))
    page = _press_bill_changes(client, web, bill)
    assert "saadeti mudelile 1" in page and "ebaõnnestus 1." in page
    assert len(seen) == (1 if key_there else 0)
    why = "AuthenticationError 401" if key_there else "NoModelKey"
    assert _errors(caplog) == [f"kaivita kohe: ai_helper_bill_changes failed: {why}"]
    assert KEY not in caplog.text and "BODY-TEXT" not in caplog.text

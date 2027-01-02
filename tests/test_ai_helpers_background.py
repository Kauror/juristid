"""«Käivita kohe» on the Haldus page runs off the request, one run at a time (ADR 0255)."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.urls import reverse

from app.ai_helpers import (
    addressees,
    background,
    bill_changes,
    koda_said,
    runner,
    valdkond,
)
from app.ai_helpers.enums import Helper, ListingState
from app.ai_helpers.models import (
    AddresseeFill,
    HelperSwitch,
    KodaProposal,
    OpinionLine,
    OpinionListing,
    PastPositions,
    ValdkondProposal,
)
from app.core.models import RecordedFailure
from app.organisations.models import Organisation
from app.register_watch import ai_call
from app.register_watch.sources import http
from app.riigikogu import analysis
from app.riigikogu.enums import AnalysisStatus
from app.riigikogu.models import Analysis
from tests import (
    factories,
    test_ai_helper_addressees,
    test_ai_helper_bill_changes,
    test_ai_helper_koda_said,
    test_ai_helper_past_positions,
    test_ai_helper_proposal_listing,
    test_ai_helper_valdkond,
)
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.test_ai_helper_bill_changes import bill as bill
from tests.test_ai_helper_bill_changes import riigikogu as riigikogu
from tests.test_register_ai_call_characterization import FakeClient, response

LIVE = pytest.mark.django_db(transaction=True, serialized_rollback=True)
KEY = "sk-test-not-a-real-key"


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def admin(client, settings):
    apply_admin_gate(settings)
    HelperSwitch.objects.update(enabled=True)
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    return client


@pytest.fixture
def helper(monkeypatch):
    """One helper that works until it is let go; ``asked`` counts its runs."""

    class Held:
        asked = 0
        failure: Exception | None = None
        go = threading.Event()
        seen: dict[str, Any] = {}

    held = Held()
    held.go = threading.Event()

    def run(switch: Any, limit: int, dry_run: bool, client: Any = None) -> runner.Result:
        held.asked += 1
        held.seen = {"limit": limit, "left": http.remaining(), "button": ai_call._button.get()}
        assert held.go.wait(30)
        if held.failure is not None:
            raise held.failure
        return runner.Result(Helper.VALDKOND, considered=5, sent=3, kept=2, rejected=1)

    runner._load()
    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, run)
    return held


def _press(client: Any, helper: str = Helper.VALDKOND) -> str:
    answer = client.post(reverse("haldus:ai_helpers_run", kwargs={"helper": helper}), follow=True)
    assert answer.status_code == 200
    return answer.content.decode()


def _page(client: Any) -> str:
    return client.get(reverse("haldus:ai_helpers")).content.decode()


def _ended() -> None:
    for thread in threading.enumerate():
        if thread.name == background.THREAD:
            thread.join(timeout=30)
            assert not thread.is_alive()


def _sessions() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        return int(cursor.fetchone()[0])


@LIVE
def test_the_page_is_back_before_the_run_ends_and_a_second_press_starts_none(
    admin, settings, helper
):
    settings.AI_HELPERS_IN_BACKGROUND = True
    before = _sessions()
    try:
        page = _press(admin)
        assert "Käivitus kell" in page and "Tulemus ilmub siia." in page
        assert background.running()
        for again in (Helper.VALDKOND, Helper.KODA_SAID):
            assert background.BUSY in _press(admin, again)
    finally:
        helper.go.set()
        _ended()
    assert helper.asked == 1
    assert helper.seen["limit"] == runner.NOW_LIMIT and helper.seen["button"]
    assert background.LIMIT_SECONDS - 60 < helper.seen["left"] <= background.LIMIT_SECONDS
    page = _page(admin)
    assert (
        "valmis: vaadati 5, saadeti mudelile 3, uusi ettepanekuid 2, "
        "kontrolli ei läbinud 1, ebaõnnestus 0." in page
    )
    assert "Tulemus ilmub siia." not in page
    assert not background.running()
    for _ in range(50):  # a closed session leaves the server's list a moment later
        if _sessions() <= before:
            break
        time.sleep(0.1)
    # Fewer is fine: one that an earlier test closed may still have been listed at the start.
    assert _sessions() <= before


@LIVE
def test_a_run_that_breaks_off_says_so_frees_the_lock_and_is_recorded(
    admin, settings, helper, monkeypatch, caplog
):
    settings.AI_HELPERS_IN_BACKGROUND = True

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(f"BODY-TEXT {KEY}")

    monkeypatch.setattr(runner, "run_one", broken)
    with caplog.at_level(logging.ERROR):
        _press(admin)
        _ended()
    assert "alustatud töö katkes. Käivita uuesti." in _page(admin)
    assert not background.running()
    assert "kaivita kohe: VALDKOND broke off: RuntimeError" in caplog.text
    assert KEY not in caplog.text and "BODY-TEXT" not in caplog.text
    row = RecordedFailure.objects.get()
    assert (row.route, row.error_type) == ("haldus:ai_helpers_run", "RuntimeError")


@pytest.mark.django_db
def test_a_run_whose_process_died_is_shown_as_broken_off(admin):
    from django.utils import timezone

    cache.set(background.NOW_KEY, "x", 60)
    started = {"run": "x", "started": timezone.now()}
    cache.set(background.LAST_KEY.format(helper=Helper.VALDKOND), started, 60)
    assert "alustatud töö katkes. Käivita uuesti." in _page(admin)
    # Another helper's run now holds the lock: this one is still broken off.
    held = background._take()
    try:
        cache.set(background.NOW_KEY, "y", 60)
        assert "alustatud töö katkes. Käivita uuesti." in _page(admin)
    finally:
        held.close()


@pytest.mark.django_db
def test_the_night_waits_a_moment_and_then_runs_beside_a_press(monkeypatch):
    said: list[str] = []
    monkeypatch.setattr(background, "NIGHT_WAITS", 0)
    held = background._take()
    try:
        with background.night(said.append):
            pass
        assert len(said) == 1
    finally:
        held.close()
    with background.night(said.append):
        assert background.running()
    assert len(said) == 1 and not background.running()


# -- the same item asked by two runs at once is saved once --------------------------------


def _twice(run: Any, client: FakeClient, answer: Any) -> Any:
    """``run`` with a model that, before it answers, lets another whole run ask and save."""
    other: list[Any] = []

    def late(request: Any) -> Any:
        if not other:
            other.append(None)
            other[0] = run(client)
        return answer(request)

    mine = run(FakeClient(late))
    assert other[0].sent == mine.sent == 1  # both asked
    assert mine.failed == other[0].failed == 0
    return mine


@pytest.mark.django_db
def test_two_runs_save_one_valdkond_proposal():
    matter = factories.MatterFactory()
    switch = test_ai_helper_valdkond._on()
    client = test_ai_helper_valdkond._answer([matter])
    mine = _twice(lambda c: valdkond.run(switch, 5, False, c), client, client.reply)
    assert ValdkondProposal.objects.count() == 1 and mine.kept == 0


@pytest.mark.django_db
def test_two_runs_save_one_opinion_line():
    submission = test_ai_helper_koda_said._sent()
    switch = test_ai_helper_koda_said._on()
    client = test_ai_helper_koda_said._answer(submission)
    mine = _twice(lambda c: koda_said.run(switch, 5, False, c), client, client.reply)
    assert OpinionLine.objects.count() == 1 and mine.kept == 0


@pytest.mark.django_db
def test_two_runs_fill_the_addressees_once():
    Organisation.objects.create(name="Rahandusministeerium")
    submission = test_ai_helper_addressees._sent()
    switch = test_ai_helper_addressees._on()
    client = test_ai_helper_addressees._answer(submission)
    mine = _twice(lambda c: addressees.run(switch, 5, False, c), client, client.reply)
    fill = AddresseeFill.objects.get()
    assert fill.organisations.count() == 1 and fill.rejected_why == "" and mine.kept == 0


@pytest.mark.django_db
@pytest.mark.parametrize("fails", [False, True])
def test_two_runs_list_an_opinions_proposals_once(fails):
    test_ai_helper_koda_said._sent(test_ai_helper_proposal_listing.TEXT)
    switch = test_ai_helper_proposal_listing._on()
    client = test_ai_helper_proposal_listing._client(*test_ai_helper_proposal_listing.ROWS)
    other: list[Any] = []

    def late(request: Any) -> Any:
        if not other:
            other.append(None)
            other[0] = test_ai_helper_proposal_listing._run(switch, client)
        return response("not json") if fails else client.reply(request)

    test_ai_helper_proposal_listing._run(switch, FakeClient(late))
    assert other[0].sent == 1
    assert KodaProposal.objects.count() == 3
    assert OpinionListing.objects.get().state == ListingState.DONE


@pytest.mark.django_db
@pytest.mark.parametrize("fails", [False, True])
def test_two_searches_keep_one_answer_and_a_failure_never_replaces_it(specialist, fails):
    current, earlier = test_ai_helper_past_positions._pair(specialist)
    client = test_ai_helper_past_positions._answer(test_ai_helper_past_positions._item(earlier))
    other: list[Any] = []

    def late(request: Any) -> Any:
        if not other:
            other.append(None)
            other[0] = test_ai_helper_past_positions._run(client)
        return response("not json") if fails else client.reply(request)

    test_ai_helper_past_positions._run(FakeClient(late))
    row = PastPositions.objects.get(matter=current)
    assert row.status == ListingState.DONE and len(row.items) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("fails", [False, True])
def test_two_runs_store_one_analysis_and_the_first_answer_stays(bill, riigikogu, fails):
    switch = test_ai_helper_bill_changes._pick(bill)
    first = test_ai_helper_bill_changes._model()
    other: list[Any] = []

    def late(prompt: str) -> Any:
        if not other:
            other.append(None)
            other[0] = bill_changes.run(switch, 5, False, first)
        if fails:
            raise RuntimeError("late")
        return {"changes": [{"provision": "§ 2.", "explanation": "Teine vastus."}]}

    bill_changes.run(switch, 5, False, analysis.MockModel(late))
    assert other[0].sent == 1
    row = Analysis.objects.get()
    assert row.status == AnalysisStatus.DONE
    assert "Teine vastus." not in json.dumps(row.result, ensure_ascii=False)

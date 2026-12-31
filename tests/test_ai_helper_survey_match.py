"""Helper 4: link LimeSurvey surveys to their Kaasamine (docs/adr/0255 §3.4).

Only survey numbers, titles and dates are read from LimeSurvey, the session key is
always released, a survey already linked or already asked about is never offered
again, «Piiratud» rounds are never sent, a pick outside the offered rounds is
dropped, and «Küsimustiku link» is written only when a person confirms.
No LimeSurvey and no external model is contacted: both are fakes.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from django.urls import reverse

from app.ai_helpers import runner, survey_match, switches
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import SurveyMatch
from app.ai_usage.models import AiOperation
from app.core.enums import Visibility
from app.matters import limesurvey
from app.matters.enums import EngagementKind
from app.matters.models import MatterEngagement
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.refusals import refused
from tests.test_register_ai_call_characterization import FakeClient, response

pytestmark = pytest.mark.django_db

HOST = "koda.limesurvey.net"


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


@pytest.fixture
def secret(settings):
    settings.LIMESURVEY_USER = "stats-only"
    settings.LIMESURVEY_PASSWORD = "not-a-real-password"  # noqa: S105
    settings.LIMESURVEY_HOSTS = (HOST,)


def _surveys(monkeypatch, rows, calls=None):
    calls = [] if calls is None else calls

    def call(host, method, params):
        calls.append((host, method))
        if method == "get_session_key":
            return "session-key"
        if method == "list_surveys":
            return rows
        return "OK"

    monkeypatch.setattr(limesurvey, "_call", call)
    return calls


def _survey(sid, title, start="2026-11-02 00:00:00", end="2026-11-20 23:59:00"):
    return {"sid": str(sid), "surveyls_title": title, "startdate": start, "expires": end}


def _round(title="Maksumuudatuste kaasamine", *, matter=None, url="", **extra):
    return MatterEngagement.objects.create(
        matter=matter or factories.MatterFactory(title="Maksuseaduse muudatus"),
        kind=EngagementKind.OTHER,
        title=title,
        alchemer_url=url,
        occurred_on=extra.pop("occurred_on", dt.date(2026, 11, 5)),
        **extra,
    )


def _answer(pick, *, confidence="h"):
    def reply(request):
        prompt = request["messages"][0]["content"]
        sid = prompt.split('<survey id="', 1)[1].split('"', 1)[0]
        item = {"id": sid, "round": pick, "confidence": confidence, "reason": "Sama teema."}
        return response(json.dumps({"items": [item]}))

    return FakeClient(reply)


def _on(**scope):
    return switches.update(
        Helper.SURVEY_MATCH,
        enabled=True,
        matters=scope.get("matters", []),
        owners=scope.get("owners", []),
        batch_size=20,
        actor=None,
    )


def test_only_numbers_titles_and_dates_are_read_and_the_key_is_released(secret, monkeypatch):
    calls = _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus"), {"sid": "x"}])
    found = survey_match.list_surveys(HOST)
    assert [m for _, m in calls] == ["get_session_key", "list_surveys", "release_session_key"]
    assert found == [
        survey_match.Survey(
            HOST, 383166, "Maksuküsitlus", dt.date(2026, 11, 2), dt.date(2026, 11, 20)
        )
    ]


def test_no_surveys_is_an_empty_list(secret, monkeypatch):
    _surveys(monkeypatch, {"status": "No surveys found"})
    assert survey_match.list_surveys(HOST) == []


def test_without_credentials_nothing_is_requested(monkeypatch, settings):
    settings.LIMESURVEY_USER = ""
    calls = _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    result = survey_match.run(_on(), 20, False, _answer(""))
    assert calls == [] and result.considered == 0
    assert survey_match.NOT_CONFIGURED in result.notes


def test_the_model_picks_a_round_and_a_person_confirms_it(secret, monkeypatch):
    chosen = _round()
    _round("Restricted round", visibility_override=Visibility.RESTRICTED)
    _round("Kaugel kaasamine", occurred_on=dt.date(2025, 1, 1))
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    client = _answer(str(chosen.pk))
    result = survey_match.run(_on(), 20, False, client)
    prompt = client.requests[0]["messages"][0]["content"]
    assert "Maksumuudatuste kaasamine" in prompt
    assert "Restricted round" not in prompt and "Kaugel kaasamine" not in prompt
    assert (result.sent, result.kept) == (1, 1)
    match = SurveyMatch.objects.get()
    assert match.engagement == chosen and match.status == ProposalStatus.PENDING
    chosen.refresh_from_db()
    assert chosen.alchemer_url == ""  # nothing is written before a person confirms
    assert AiOperation.objects.filter(service=survey_match.SERVICE).exists()

    person = factories.UserFactory()
    survey_match.accept(match, actor=person)
    chosen.refresh_from_db()
    assert chosen.alchemer_url == f"https://{HOST}/383166"
    assert limesurvey.survey_ref(chosen.alchemer_url) == (HOST, 383166)
    match.refresh_from_db()
    assert match.status == ProposalStatus.ACCEPTED and match.decided_by == person
    with refused(survey_match.ALREADY):
        survey_match.accept(match, actor=person)


def test_a_pick_outside_the_offered_rounds_is_dropped(secret, monkeypatch):
    _round()
    elsewhere = _round("Piiratud", visibility_override=Visibility.RESTRICTED)
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    result = survey_match.run(_on(), 20, False, _answer(str(elsewhere.pk)))
    match = SurveyMatch.objects.get()
    assert match.engagement is None and match.status == ProposalStatus.REJECTED
    assert result.rejected == 1
    with refused(survey_match.ALREADY):
        survey_match.accept(match, actor=factories.UserFactory())


def test_linked_and_already_asked_surveys_are_not_offered_again(secret, monkeypatch):
    _round()
    _round("Seotud", url=f"https://{HOST}/111111")
    _surveys(monkeypatch, [_survey(111111, "Seotud"), _survey(383166, "Maksuküsitlus")])
    client = _answer("")
    survey_match.run(_on(), 20, False, client)
    assert (
        len(client.requests) == 1
        and '<survey id="383166"' in client.requests[0]["messages"][0]["content"]
    )
    survey_match.run(_on(), 20, False, client)
    assert len(client.requests) == 1


def test_a_survey_with_no_nearby_round_is_not_stored(secret, monkeypatch):
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    client = _answer("")
    result = survey_match.run(_on(), 20, False, client)
    assert client.requests == [] and not SurveyMatch.objects.exists()
    assert result.considered == 1 and result.notes


def test_a_link_set_meanwhile_is_never_overwritten(secret, monkeypatch):
    chosen = _round()
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    survey_match.run(_on(), 20, False, _answer(str(chosen.pk)))
    MatterEngagement.objects.filter(pk=chosen.pk).update(alchemer_url=f"https://{HOST}/999999")
    with refused(survey_match.TAKEN):
        survey_match.accept(SurveyMatch.objects.get(), actor=factories.UserFactory())
    chosen.refresh_from_db()
    assert chosen.alchemer_url.endswith("999999")


def test_dismissing_writes_nothing(secret, monkeypatch):
    chosen = _round()
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    survey_match.run(_on(), 20, False, _answer(str(chosen.pk)))
    match = survey_match.dismiss(SurveyMatch.objects.get(), actor=factories.UserFactory())
    assert match.status == ProposalStatus.DISMISSED
    chosen.refresh_from_db()
    assert chosen.alchemer_url == ""
    with refused(survey_match.ALREADY):
        survey_match.dismiss(match, actor=None)


def test_the_switch_scope_limits_the_rounds(secret, monkeypatch):
    in_scope = factories.MatterFactory(title="Valitud teema")
    _round("Valitud kaasamine", matter=in_scope)
    _round("Muu kaasamine")
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    client = _answer("")
    survey_match.run(_on(matters=[in_scope]), 20, False, client)
    prompt = client.requests[0]["messages"][0]["content"]
    assert "Valitud kaasamine" in prompt and "Muu kaasamine" not in prompt


def test_the_administrator_confirms_on_the_page(client, secret, monkeypatch):
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    chosen = _round()
    _surveys(monkeypatch, [_survey(383166, "Maksuküsitlus")])
    survey_match.run(_on(), 20, False, _answer(str(chosen.pk)))
    html = client.get(reverse("haldus:ai_helpers")).content.decode()
    assert "Maksuküsitlus" in html and "Sama teema." in html
    match = SurveyMatch.objects.get()
    client.post(
        reverse("haldus:ai_helpers_survey_match_decide", kwargs={"pk": match.pk}),
        {"otsus": "kinnita"},
    )
    chosen.refresh_from_db()
    assert chosen.alchemer_url == f"https://{HOST}/383166"


def test_the_switch_starts_off_and_the_runner_finds_the_helper():
    assert switches.switch_for(Helper.SURVEY_MATCH).enabled is False
    runner._load()
    assert Helper.SURVEY_MATCH in runner.RUNNERS and Helper.SURVEY_MATCH in runner.PANELS


@pytest.mark.historical_migration
def test_the_survey_switch_migration_reverses_and_reapplies_over_switched_on_helpers():
    """`ai_helpers/0006` over rows: reversed, it takes only its own switch (with its log);
    applied again, that switch comes back off and the others are untouched."""
    from tests.test_ai_helpers_switches import _migrate_switches_to

    other = switches.update(
        Helper.VALDKOND, enabled=True, matters=[], owners=[], batch_size=9, actor=None
    )
    _on()
    try:
        _migrate_switches_to(("ai_helpers", "0005_survey_match"))
        _migrate_switches_to(("ai_helpers", "0006_the_survey_switch"))
    finally:
        _migrate_switches_to(("ai_helpers", "0006_the_survey_switch"))
    from app.ai_helpers.models import HelperSwitch

    assert HelperSwitch.objects.get(helper=Helper.SURVEY_MATCH).enabled is False
    other.refresh_from_db()
    assert other.enabled is True and other.batch_size == 9


# The LimeSurvey login is the nightly jobs' only (register-watch.env), never the web
# application's (14.12.2026): helper 4 runs with the nightly `survey-stats` step, and the
# page reads that step's last record to say whether the host has the login.


def _night(outcome, days_ago=0):
    from django.utils import timezone

    from app.core.models import NightlyStepRecord

    when = timezone.now() - dt.timedelta(days=days_ago)
    return NightlyStepRecord.objects.create(
        cycle_start=when, step="survey-stats", outcome=outcome, recorded_at=when
    )


@pytest.mark.parametrize(
    "outcome, days_ago, expected",
    [
        ("SUCCEEDED_NO_NEW", 0, True),
        ("SUCCEEDED", 1, True),
        ("FAILED", 0, True),
        ("SKIPPED_DELIBERATE", 0, False),
        ("SUCCEEDED", survey_match.HOST_RECORD_DAYS + 1, False),
        (None, 0, False),
    ],
)
def test_the_page_knows_the_host_has_the_login_from_the_nightly_record(
    settings, outcome, days_ago, expected
):
    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    if outcome:
        _night(outcome, days_ago)
    panel = survey_match.panel()
    assert panel["configured"] is expected
    assert panel["runs_here"] is False


def test_the_page_says_the_helper_runs_at_night_when_only_the_host_has_the_login(client, settings):
    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    _night("SUCCEEDED_NO_NEW")
    _on()
    html = client.get(reverse("haldus:ai_helpers")).content.decode()
    assert "ei ole seadistatud" not in html
    assert "on öise töö käes" in html
    # No button that could not work here (KO 31.12.2026).
    run = reverse("haldus:ai_helpers_run", kwargs={"helper": Helper.SURVEY_MATCH})
    assert run not in html
    settings.LIMESURVEY_USER = settings.LIMESURVEY_PASSWORD = "synthetic"  # noqa: S105
    assert run in client.get(reverse("haldus:ai_helpers")).content.decode()


def test_run_now_without_the_login_here_runs_nothing_and_says_when_it_runs(
    client, settings, monkeypatch
):
    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    _on()
    ran: list = []
    monkeypatch.setattr(runner, "run_one", lambda *a, **k: ran.append(a))
    response = client.post(
        reverse("haldus:ai_helpers_run", kwargs={"helper": Helper.SURVEY_MATCH}), follow=True
    )
    assert ran == []
    assert survey_match.AT_NIGHT in response.content.decode()


@pytest.mark.parametrize("with_link", [False, True])
def test_the_nightly_step_runs_helper_four_with_the_hosts_login(secret, monkeypatch, with_link):
    import io

    from django.core.management import call_command

    if with_link:
        _round(url=f"https://{HOST}/383166")
    monkeypatch.setattr(
        limesurvey,
        "_call",
        lambda host, method, params: (
            "session-key"
            if method == "get_session_key"
            else ("3" if method == "get_summary" else "OK")
        ),
    )
    asked: list = []

    def run_one(helper, **kwargs):
        asked.append(helper)
        return runner.Result(helper, state=runner.OFF)

    monkeypatch.setattr(runner, "run_one", run_one)
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    assert asked == [Helper.SURVEY_MATCH]
    assert "Küsimustike sidumine: väljas" in out.getvalue()
    assert out.getvalue().rstrip().splitlines()[-1].startswith("OUTCOME-JSON ")


def test_the_nightly_step_without_a_login_runs_no_helper(settings, monkeypatch):
    import io

    from django.core.management import call_command

    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    asked: list = []
    monkeypatch.setattr(runner, "run_one", lambda helper, **k: asked.append(helper))
    call_command("fetch_survey_stats", "--outcome-json", stdout=io.StringIO())
    assert asked == []


def test_a_helper_that_raises_never_changes_the_steps_verdict(secret, monkeypatch):
    import io

    from django.core.management import call_command

    def run_one(helper, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(runner, "run_one", run_one)
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    lines = out.getvalue().rstrip().splitlines()
    assert "Küsimustike sidumine: ebaõnnestus (vt logi)" in lines
    assert lines[-1] == 'OUTCOME-JSON {"status": "NONE", "read": 0, "failed": 0}'

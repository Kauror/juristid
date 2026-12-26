"""LimeSurvey response counts beside a `Kaasamine` (docs/adr/0246).

The rules held here: only koda's own LimeSurvey is ever addressed and only the
survey id leaves the application; the session key is always released; unset
credentials mean nothing is requested; a failed read keeps the last good count
and never overwrites a person's own `Vastuseid`; the label says «Küsimustiku
link».
"""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command

from app.matters import limesurvey
from app.matters.engagement_forms import EngagementForm
from app.matters.enums import EngagementKind
from app.matters.models import EngagementSurveyStat, MatterEngagement
from app.matters.timeline import engagement_milestone
from tests import factories

pytestmark = pytest.mark.django_db

URL = "https://koda.limesurvey.net/383166?newtest=Y"


@pytest.mark.parametrize(
    "url, expected",
    [
        (URL, ("koda.limesurvey.net", 383166)),
        ("https://koda.limesurvey.net/index.php/383166", ("koda.limesurvey.net", 383166)),
        (
            "https://koda.limesurvey.net/index.php/survey/index/sid/383166/lang/et",
            ("koda.limesurvey.net", 383166),
        ),
        ("https://koda.limesurvey.net/index.php?sid=383166", ("koda.limesurvey.net", 383166)),
        ("https://other.limesurvey.net/383166", None),
        ("http://koda.limesurvey.net/383166", None),
        ("https://user:pw@koda.limesurvey.net/383166", None),
        ("https://koda.limesurvey.net/abc", None),
        ("https://survey.alchemer.eu/naidis", None),
        ("", None),
    ],
)
def test_the_survey_id_is_read_from_koda_limesurvey_addresses_only(url, expected):
    assert limesurvey.survey_ref(url) == expected


@pytest.fixture
def secret(settings):
    settings.LIMESURVEY_USER = "stats-only"
    settings.LIMESURVEY_PASSWORD = "not-a-real-password"  # noqa: S105
    settings.LIMESURVEY_HOSTS = ("koda.limesurvey.net",)


def _transport(calls, *, key="session-key", completed="12", incomplete="3"):
    def call(host, method, params):
        calls.append((host, method))
        if method == "get_session_key":
            return key
        if method == "release_session_key":
            return "OK"
        return completed if params[2] == "completed_responses" else incomplete

    return call


def test_fetch_reads_both_counts_and_always_releases_the_session(secret):
    calls: list = []
    counts = limesurvey.fetch("koda.limesurvey.net", 383166, call=_transport(calls))
    assert (counts.completed, counts.incomplete) == (12, 3)
    assert calls[-1] == ("koda.limesurvey.net", "release_session_key")


def test_a_refused_sign_in_is_an_error_and_no_count_is_asked_for(secret):
    calls: list = []
    with pytest.raises(limesurvey.SurveyError):
        limesurvey.fetch(
            "koda.limesurvey.net", 383166, call=_transport(calls, key={"status": "Invalid user"})
        )
    assert [m for _, m in calls] == ["get_session_key"]


def test_the_session_is_released_when_a_count_fails(secret):
    calls: list = []
    with pytest.raises(limesurvey.SurveyError):
        limesurvey.fetch("koda.limesurvey.net", 383166, call=_transport(calls, completed="x"))
    assert calls[-1][1] == "release_session_key"


@pytest.mark.parametrize(
    "status, message",
    [
        ("No permission", "lugemise õigust"),
        ("Invalid surveyid", "Sellist küsimustikku"),
        ("Invalid session key", "ei lubanud sisse"),
        ("Something new", "ei olnud arvu"),
    ],
)
def test_a_refused_summary_says_why_in_words_and_releases_the_session(secret, status, message):
    calls: list = []
    with pytest.raises(limesurvey.SurveyError, match=message) as raised:
        limesurvey.fetch(
            "koda.limesurvey.net", 383166, call=_transport(calls, completed={"status": status})
        )
    assert not isinstance(raised.value, limesurvey.SurveyNotActive)
    assert calls[-1][1] == "release_session_key"


def test_a_survey_that_is_not_active_is_not_a_failed_read(secret, monkeypatch):
    """LimeSurvey has no responses table for an inactive survey («No available data»).
    The night is still OK, a never-active survey shows no count, and a survey that
    had a count keeps it."""
    never = _engagement()
    had = _engagement(url="https://koda.limesurvey.net/574241")
    EngagementSurveyStat.objects.create(
        engagement=had, survey_id=574241, completed=7, incomplete=1, read_at="2026-12-01T02:00Z"
    )
    monkeypatch.setattr(
        limesurvey,
        "_call",
        _transport([], completed={"status": "No available data"}),
    )
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", stdout=out)

    assert "Loetud 2 (neist mitteaktiivseid 2), ebaõnnestus 0." in out.getvalue()
    assert engagement_milestone(never).sub.find("Küsimustikus") == -1
    stat = EngagementSurveyStat.objects.get(engagement=had)
    assert (stat.completed, stat.error) == (7, "Küsimustik ei ole LimeSurveys aktiivne")


def test_nothing_is_requested_without_credentials(settings):
    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    with pytest.raises(limesurvey.SurveyError):
        limesurvey.fetch("koda.limesurvey.net", 383166, call=_transport([]))
    out = io.StringIO()
    call_command("fetch_survey_stats", stdout=out)
    assert "ei ole seadistatud" in out.getvalue()
    assert not EngagementSurveyStat.objects.exists()


def _engagement(url=URL, **extra):
    return MatterEngagement.objects.create(
        matter=factories.MatterFactory(),
        kind=EngagementKind.OTHER,
        title="Kaasamine",
        alchemer_url=url,
        **extra,
    )


def test_the_command_stores_counts_and_leaves_the_persons_own_figure_alone(secret, monkeypatch):
    engagement = _engagement(response_count=40)
    monkeypatch.setattr(limesurvey, "_call", _transport([]))
    out = io.StringIO()

    call_command("fetch_survey_stats", "--pause", "0", stdout=out)

    stat = EngagementSurveyStat.objects.get(engagement=engagement)
    assert (stat.survey_id, stat.completed, stat.incomplete, stat.error) == (383166, 12, 3, "")
    assert stat.read_at is not None
    engagement.refresh_from_db()
    assert engagement.response_count == 40


def test_a_failed_read_keeps_the_last_good_count_and_says_it_failed(secret, monkeypatch):
    engagement = _engagement()
    monkeypatch.setattr(limesurvey, "_call", _transport([]))
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())

    def broken(host, method, params):
        raise limesurvey.SurveyError("LimeSurvey ei vastanud")

    monkeypatch.setattr(limesurvey, "_call", broken)
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())

    stat = EngagementSurveyStat.objects.get(engagement=engagement)
    assert stat.completed == 12
    assert stat.error == "LimeSurvey ei vastanud"


def test_the_dry_run_asks_nothing_and_writes_nothing(secret, monkeypatch):
    _engagement()
    monkeypatch.setattr(limesurvey, "_call", lambda *a: pytest.fail("a dry run must not call out"))
    out = io.StringIO()
    call_command("fetch_survey_stats", "--dry-run", stdout=out)
    assert "Kuivjooks: 1 küsimustikku" in out.getvalue()
    assert not EngagementSurveyStat.objects.exists()


def test_an_address_that_is_not_koda_limesurvey_is_never_contacted(secret, monkeypatch):
    _engagement("https://survey.alchemer.eu/naidis")
    monkeypatch.setattr(limesurvey, "_call", lambda *a: pytest.fail("no call expected"))
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())
    assert not EngagementSurveyStat.objects.exists()


def test_the_round_reads_the_count_with_its_time_and_the_persons_figure_separately(
    secret, monkeypatch
):
    engagement = _engagement(response_count=40)
    monkeypatch.setattr(limesurvey, "_call", _transport([]))
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())

    sub = engagement_milestone(engagement).sub

    assert "Vastuseid 40" in sub
    assert "Küsimustikus 12 vastust, seisuga " in sub


def test_a_round_without_a_read_shows_no_survey_line():
    assert "Küsimustikus" not in engagement_milestone(_engagement()).sub


def test_the_field_is_called_kusimustiku_link():
    assert EngagementForm.base_fields["alchemer_url"].label == "Küsimustiku link"


# -- the nightly step (ADR 0246 amendment) ----------------------------------------------------


def _outcome_line(out: io.StringIO) -> dict:
    import json

    lines = [x for x in out.getvalue().splitlines() if x.startswith("OUTCOME-JSON ")]
    assert len(lines) == 1, out.getvalue()
    return json.loads(lines[0].removeprefix("OUTCOME-JSON "))


def test_the_outcome_line_says_off_when_the_host_has_no_limesurvey_user(settings):
    settings.LIMESURVEY_USER = ""
    settings.LIMESURVEY_PASSWORD = ""
    out = io.StringIO()
    call_command("fetch_survey_stats", "--outcome-json", stdout=out)
    assert _outcome_line(out) == {"status": "OFF", "read": 0, "failed": 0}


def test_the_outcome_line_says_none_when_no_round_has_a_questionnaire_link(secret):
    out = io.StringIO()
    call_command("fetch_survey_stats", "--outcome-json", stdout=out)
    assert _outcome_line(out) == {"status": "NONE", "read": 0, "failed": 0}


def test_the_outcome_line_counts_what_was_read_and_what_was_not(secret, monkeypatch):
    _engagement()
    monkeypatch.setattr(limesurvey, "_call", _transport([]))
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    assert _outcome_line(out) == {"status": "OK", "read": 1, "failed": 0}

    def broken(host, method, params):
        raise limesurvey.SurveyError("LimeSurvey ei vastanud")

    monkeypatch.setattr(limesurvey, "_call", broken)
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    assert _outcome_line(out) == {"status": "FAILED", "read": 0, "failed": 1}


def test_the_outcome_line_is_not_printed_unless_asked_for(secret):
    out = io.StringIO()
    call_command("fetch_survey_stats", stdout=out)
    assert "OUTCOME-JSON" not in out.getvalue()


@pytest.mark.parametrize(
    "rc, reported, verdict",
    [
        (0, {"status": "OFF"}, "SKIPPED_DELIBERATE"),
        (0, {"status": "NONE"}, "SUCCEEDED_NO_NEW"),
        (0, {"status": "OK", "read": 3, "failed": 0}, "SUCCEEDED"),
        (0, {"status": "PARTIAL", "read": 2, "failed": 1}, "PARTIAL"),
        (0, {"status": "FAILED", "read": 0, "failed": 4}, "FAILED"),
        (1, {"status": "OK", "read": 3, "failed": 0}, "FAILED"),
        (1, None, "FAILED"),
        (0, None, "SKIPPED_UNEXPECTED"),
        (0, {"status": "???"}, "FAILED"),
    ],
)
def test_the_nightly_step_is_classified_from_the_commands_own_line(rc, reported, verdict):
    import datetime as dt

    from app.core import nightly_outcome

    result = nightly_outcome.classify(
        "survey-stats", since=dt.datetime(2026, 12, 8, tzinfo=dt.UTC), rc=rc, reported=reported
    )
    assert result.outcome == verdict
    assert "survey-stats" in nightly_outcome.STEPS
    assert "survey-stats" in nightly_outcome.NEW_STEPS


# -- the password never reaches a log, an outcome line or a stored error ------------------------

PASSWORD = "not-a-real-password"  # noqa: S105  (the `secret` fixture's value)


class _Answer:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit: int = -1) -> bytes:
        return self._body


@pytest.mark.parametrize(
    "failure",
    [
        # a network error whose own text carries the request body (and so the password)
        lambda request: (_ for _ in ()).throw(
            __import__("urllib.error").error.URLError(f"failed sending {request.data!r}")
        ),
        lambda request: (_ for _ in ()).throw(TimeoutError(f"timeout {request.data!r}")),
        # LimeSurvey echoing the credentials back in an error object
        lambda request: _Answer(
            b'{"error": "bad login stats-only / ' + PASSWORD.encode() + b'", "id": 1}'
        ),
        # an answer that is not JSON but contains the credentials
        lambda request: _Answer(b"<html>stats-only " + PASSWORD.encode() + b"</html>"),
    ],
)
def test_no_failure_puts_the_password_in_the_outcome_line_the_log_or_the_stored_error(
    secret, monkeypatch, caplog, failure
):
    _engagement()
    monkeypatch.setattr(limesurvey._OPENER, "open", lambda request, timeout=None: failure(request))
    out = io.StringIO()
    with caplog.at_level("DEBUG"):
        call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)

    assert _outcome_line(out)["status"] == "FAILED"
    stat = EngagementSurveyStat.objects.get()
    everything = out.getvalue() + stat.error + caplog.text
    assert PASSWORD not in everything
    assert "stats-only" not in everything


def test_a_successful_run_does_not_print_the_password_either(secret, monkeypatch, caplog):
    _engagement()
    monkeypatch.setattr(limesurvey, "_call", _transport([]))
    out = io.StringIO()
    with caplog.at_level("DEBUG"):
        call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    assert PASSWORD not in out.getvalue() + caplog.text
    assert "stats-only" not in out.getvalue() + caplog.text


def test_a_night_with_only_inactive_surveys_is_ok(secret, monkeypatch):
    _engagement()
    monkeypatch.setattr(
        limesurvey, "_call", _transport([], completed={"status": "No available data"})
    )
    out = io.StringIO()
    call_command("fetch_survey_stats", "--pause", "0", "--outcome-json", stdout=out)
    assert _outcome_line(out) == {"status": "OK", "read": 1, "failed": 0}

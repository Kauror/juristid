"""A questionnaire's count: from the address asked, for the link on the round."""

from __future__ import annotations

import http.client
import io
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request

import pytest
from django.core.management import call_command
from django.utils import timezone

from app.matters import limesurvey
from app.matters.enums import EngagementKind
from app.matters.management.commands import fetch_survey_stats
from app.matters.models import EngagementSurveyStat, MatterEngagement
from app.matters.timeline import engagement_milestone
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def connection(settings):
    settings.LIMESURVEY_USER = "stats-only"
    settings.LIMESURVEY_PASSWORD = "not-a-real-password"  # noqa: S105
    settings.LIMESURVEY_HOSTS = ("koda.limesurvey.net",)


def _round(survey: int) -> MatterEngagement:
    return MatterEngagement.objects.create(
        matter=factories.MatterFactory(),
        kind=EngagementKind.values[0],
        title="Küsitlus",
        alchemer_url=f"https://koda.limesurvey.net/{survey}",
    )


def _shown(engagement) -> str:
    return str(engagement_milestone(MatterEngagement.objects.get(pk=engagement.pk)))


def test_a_changed_link_does_not_show_the_old_count(monkeypatch):
    engagement = _round(111111)
    EngagementSurveyStat.objects.create(
        engagement=engagement, survey_id=111111, completed=14, read_at=timezone.now()
    )
    assert "Küsimustikus 14 vastust" in _shown(engagement)

    engagement.alchemer_url = "https://koda.limesurvey.net/222222"
    engagement.save()
    assert "Küsimustikus" not in _shown(engagement)

    # Nor after a night on which the new one could not be read.
    def broken(*_args):
        raise limesurvey.SurveyError("LimeSurvey ei vastanud")

    monkeypatch.setattr(limesurvey, "fetch", broken)
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())
    assert "Küsimustikus" not in _shown(engagement)


def test_past_the_limit_the_newest_rounds_are_read(monkeypatch):
    _round(111111)
    _round(222222)
    asked: list[int] = []

    def fetch(_host, survey_id):
        asked.append(survey_id)
        return limesurvey.Counts(1, 0)

    monkeypatch.setattr(fetch_survey_stats, "MAX_SURVEYS", 1)
    monkeypatch.setattr(limesurvey, "fetch", fetch)
    call_command("fetch_survey_stats", "--pause", "0", stdout=io.StringIO())

    assert asked == [222222]


def test_a_broken_answer_is_one_questionnaires_failure(monkeypatch):
    class Broken:
        def open(self, *_args, **_kwargs):
            raise http.client.BadStatusLine("?")

    monkeypatch.setattr(limesurvey, "_OPENER", Broken(), raising=False)
    monkeypatch.setattr("urllib.request.urlopen", Broken().open)
    monkeypatch.setattr(limesurvey.outbound, "is_closed", lambda: False)
    with pytest.raises(limesurvey.SurveyError):
        limesurvey._call("koda.limesurvey.net", "get_session_key", [])


def test_only_the_address_asked_is_contacted():
    visited: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visited.append(self.path)
            self.send_response(302 if self.path == "/algus" else 200)
            self.send_header("Location", "/mujal")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{server.server_port}/algus"
        with pytest.raises(OSError, match="302"):
            limesurvey._OPENER.open(Request(address), timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    assert visited == ["/algus"]

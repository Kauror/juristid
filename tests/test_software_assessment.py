"""The optional model assessment of the waiting updates (docs/adr/0256 amendment): off by default,
switched only by a verified technical administrator, asked once per change of the findings or on
request, sent names and versions only, stored as advice."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.ai_usage.models import AiOperation
from app.software_updates import assess, reading
from app.software_updates.models import Assessment, AssessmentSetting
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.test_software_updates import DATA, _issue


class FakeClient:
    def __init__(self, items: list[dict] | None = None, stop: str = "end_turn") -> None:
        self.sent: list[dict] = []
        self.items = (
            items
            if items is not None
            else [
                {
                    "component": "django",
                    "verdict": "now",
                    "why": "turvaparandus",
                    "changes": "ainult parandused",
                    "risk": "low",
                },
                {
                    "component": "pypdf",
                    "verdict": "soon",
                    "why": "väike",
                    "changes": "uued võimalused",
                    "risk": "low",
                },
                {
                    "component": "Kokkuvõte",
                    "verdict": "wait",
                    "why": "järjekord",
                    "changes": "-",
                    "risk": "low",
                },
            ]
        )
        self.stop = stop
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.sent.append(request)
        return SimpleNamespace(
            stop_reason=self.stop,
            model="claude-test",
            usage=SimpleNamespace(input_tokens=300, output_tokens=200),
            content=[SimpleNamespace(type="text", text=json.dumps({"items": self.items}))],
        )


def _reading(fingerprint: str = "ab12"):
    raw = _issue(extra="").replace(b"ab12", fingerprint.encode())
    return reading.record(raw, {})


@pytest.mark.django_db
def test_it_starts_off_and_an_off_switch_sends_nothing() -> None:
    assert AssessmentSetting.objects.get(pk=1).enabled is False
    _reading()
    client = FakeClient()
    assert assess.run(client=client).state == "off"
    assert client.sent == [] and not Assessment.objects.exists()


@pytest.mark.django_db
def test_on_it_assesses_once_per_change_of_the_findings() -> None:
    assess.switch(True, None)
    _reading("ab12")
    client = FakeClient()
    first = assess.run(client=client)
    assert first.state == "done"
    assert first.line == "now: django; next release: pypdf"
    assert assess.run(client=client).state == "nothing"  # unchanged: not asked again
    _reading("cd34")
    assert assess.run(client=client).state == "done"
    assert len(client.sent) == 2
    assert AiOperation.objects.filter(service="software_assessment").count() == 2


@pytest.mark.django_db
def test_a_request_asks_again_for_an_unchanged_reading() -> None:
    assess.switch(True, None)
    _reading()
    client = FakeClient()
    assess.run(client=client)
    assess.request_new(None)
    assert assess.run(client=client).state == "done"
    assert AssessmentSetting.objects.get(pk=1).requested_at is None
    assert len(client.sent) == 2


@pytest.mark.django_db
def test_only_names_versions_and_rules_are_sent() -> None:
    assess.switch(True, None)
    _reading()
    client = FakeClient()
    assess.run(client=client)
    sent = client.sent[0]["messages"][0]["content"]
    assert "Python package django 5.2.19 -> 5.2.20 (patch)" in sent
    assert "django 5.2.19 (not 6.1.4): LTS" in sent
    assert "Django stays on the 5.2 LTS line until the 6.2 LTS" in sent
    assert client.sent[0]["output_config"]["format"]["type"] == "json_schema"


@pytest.mark.django_db
def test_an_unusable_answer_is_kept_as_a_failure() -> None:
    assess.switch(True, None)
    _reading()
    outcome = assess.run(client=FakeClient(stop="max_tokens"))
    assert outcome.state == "failed"
    stored = Assessment.objects.get()
    assert not stored.succeeded and "stop_reason max_tokens" in stored.problem
    # a failure does not count as assessed: the next run tries again
    assert assess.run(client=FakeClient()).state == "done"


@pytest.mark.django_db
def test_a_verdict_outside_the_list_is_dropped() -> None:
    assess.switch(True, None)
    _reading()
    items = [{"component": "x", "verdict": "maybe", "why": "", "changes": "", "risk": "low"}]
    assess.run(client=FakeClient(items))
    assert Assessment.objects.get().items == []


@pytest.mark.django_db
def test_nothing_waiting_is_not_assessed() -> None:
    assess.switch(True, None)
    data = dict(DATA, packages=[])
    reading.record(_issue("Update watch: 0 security, 0 updates (2026-12-12)", data), {})
    client = FakeClient()
    assert assess.run(client=client).state == "nothing" and client.sent == []


@pytest.mark.django_db
def test_the_command_prints_the_line_the_monitor_forwards(monkeypatch) -> None:
    assess.switch(True, None)
    _reading()
    monkeypatch.setattr(assess.ai_call, "make_client", lambda *a, **k: FakeClient())
    out = io.StringIO()
    call_command("assess_software_updates", stdout=out)
    assert out.getvalue().strip().endswith("ASSESSMENT: done: now: django; next release: pypdf")


@pytest.fixture
def _gate(settings):
    return apply_admin_gate(settings)


@pytest.mark.django_db
def test_only_a_verified_technical_administrator_switches_it(client, _gate):
    url = reverse("haldus:software_assessment")
    assert client.post(url, {"sees": "1"}).status_code in (302, 403, 404)
    assert AssessmentSetting.objects.get(pk=1).enabled is False
    admin, secret = full_admin()
    verified(client, admin, secret)
    client.post(url, {"sees": "1"})
    assert AssessmentSetting.objects.get(pk=1).enabled is False


@pytest.mark.django_db
def test_the_page_switches_requests_and_shows_the_advice(client, _gate):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    page = client.get(reverse("haldus:software")).content.decode()
    assert "Claude'i hinnang" in page and "Lülita sisse" in page
    client.post(reverse("haldus:software_assessment"), {"sees": "1"})
    switch = AssessmentSetting.objects.get(pk=1)
    assert switch.enabled and switch.changed_by == tech
    client.post(reverse("haldus:software_assessment_request"))
    assert AssessmentSetting.objects.get(pk=1).requested_at is not None
    stored = _reading()
    stored.read_at = timezone.now()
    stored.save()
    assess.run(client=FakeClient())
    page = client.get(reverse("haldus:software")).content.decode()
    assert "Uuenda kohe" in page and "turvaparandus" in page and "Lülita välja" in page


@pytest.mark.historical_migration
@pytest.mark.django_db
def test_the_assessment_migration_reverses_and_reapplies_over_readings_and_an_assessment():
    """`software_updates/0002` over rows: readings stay; reversed, the switch and the
    assessments go with their tables; applied again, the switch comes back off."""
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    from app.software_updates.models import WatchReading

    def migrate_to(name: str) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([("software_updates", name)])

    one = _reading()
    Assessment.objects.create(reading=one, fingerprint="ab12", succeeded=True)
    AssessmentSetting.objects.update_or_create(pk=1, defaults={"enabled": True})
    try:
        migrate_to("0001_initial")
        migrate_to("0002_assessment_switch_off")
    finally:
        migrate_to("0002_assessment_switch_off")
    assert WatchReading.objects.filter(pk=one.pk).exists()
    assert not Assessment.objects.exists()
    assert AssessmentSetting.objects.get(pk=1).enabled is False

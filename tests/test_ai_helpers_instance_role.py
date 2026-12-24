"""The AI helpers in a test instance say «väljas», they do not fail (docs/adr/0271).

A test instance holds a copy of the live database, so its helpers' switches arrive on.
Nothing is asked, and nothing is recorded as a failure either: the Teema's button is not
offered and a press is answered in a sentence, Haldus says the helper is off, and the
nightly step is a deliberate skip. What the live instance had already found stays readable.
"""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.ai_helpers import runner, switches
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch, PastPositions
from app.ai_usage.models import AiOperation
from app.core import nightly_outcome
from app.software_updates import assess
from app.software_updates.models import Assessment, AssessmentSetting
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.test_ai_helper_past_positions import _decide_url, _on, _pair, _tab
from tests.test_software_assessment import _reading

pytestmark = pytest.mark.django_db


@pytest.fixture
def as_test(settings):
    settings.JURISTID_INSTANCE_ROLE = "test"


def test_the_teemas_button_is_not_offered_and_a_press_is_answered_off(client, specialist, as_test):
    current, _earlier = _pair(specialist)
    _on()
    client.force_login(specialist)
    tab = client.get(_tab(current))
    assert tab.status_code == 200 and "Käivita kohe" not in tab.content.decode()
    pressed = client.post(_decide_url(current), {"otsus": "kaivita"}, follow=True)
    assert pressed.status_code == 200 and "Väljas." in pressed.content.decode()
    assert not PastPositions.objects.exists() and not AiOperation.objects.exists()


def test_haldus_says_the_helper_is_off(client, settings, as_test):
    apply_admin_gate(settings)
    HelperSwitch.objects.update(enabled=True)
    tech, code = technical_admin()
    full_admin()
    verified(client, tech, code)
    for helper in (Helper.VALDKOND, Helper.PAST_POSITIONS, Helper.OUTCOMES):
        said = client.post(reverse("haldus:ai_helpers_run", kwargs={"helper": helper}), follow=True)
        assert said.status_code == 200
        assert f"«{Helper(helper).label}» ei käivitunud: väljas." in said.content.decode()
    assert not AiOperation.objects.exists()


def test_the_nightly_step_is_a_deliberate_skip_with_every_switch_on(as_test):
    HelperSwitch.objects.update(enabled=True)
    assert HelperSwitch.objects.filter(enabled=True).exists()
    out = io.StringIO()
    call_command("run_ai_helpers", "--nightly", "--outcome-json", stdout=out)
    line = out.getvalue().strip().splitlines()[-1]
    reported = json.loads(line.removeprefix("OUTCOME-JSON "))
    assert {h["state"] for h in reported["helpers"]} == {runner.OFF}
    verdict = nightly_outcome._ai_helpers(timezone.now(), 0, reported)
    assert verdict.outcome == nightly_outcome.SKIPPED_DELIBERATE
    assert not AiOperation.objects.exists()


def test_the_switches_themselves_are_left_as_they_were_copied(as_test):
    """So the pages still show what the live instance found."""
    HelperSwitch.objects.update(enabled=True)
    runner.run()
    assert all(switches.is_on(h) for h in HelperSwitch.objects.values_list("helper", flat=True))


def test_the_software_assessment_is_off_and_stores_no_failure(as_test):
    _reading()
    AssessmentSetting.objects.filter(pk=1).update(enabled=True)
    assert assess.run(force=True).state == "off"
    assert not Assessment.objects.exists() and not AiOperation.objects.exists()

"""Every on/off setting is watched for a value nobody can read as on or off.

`config/env.py` reads anything it does not recognise as off. The start-up check
and `deployment_readiness` say so for every such setting `config/settings.py`
reads, and for a blank one where the setting is otherwise on. They name the
variable and never what it holds, and they never stop a start.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from django.core.checks import WARNING
from django.core.management import call_command

from app.core import deployment
from app.core.checks import check_runtime_safety

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import settings_inventory as inventory  # noqa: E402

FLAGS = {row.variable: row for row in inventory.rows() if row.kind == "bool"}


def test_every_on_off_setting_is_watched():
    assert set(FLAGS) - set(deployment.BOOLEAN_ENVIRONMENT_VARIABLES) == set()


def test_the_settings_that_are_on_unless_said_otherwise_are_known():
    on = {name for name, row in FLAGS.items() if row.default != "False"}
    assert on == deployment.ON_UNLESS_SET_OFF


@pytest.mark.parametrize("name", sorted(deployment.ON_UNLESS_SET_OFF))
def test_a_blank_value_that_switches_something_off_is_reported(name):
    assert set(deployment.unparseable_boolean_variables({name: " "})) == {name}


def test_a_blank_value_that_changes_nothing_is_not_reported():
    assert deployment.unparseable_boolean_variables({"MCP_ENABLED": ""}) == {}


def _start_up_message(monkeypatch, name: str, value: str):
    monkeypatch.setenv(name, value)
    return {problem.id: problem for problem in check_runtime_safety(None)}["juristid.W015"]


@pytest.mark.django_db
def test_the_start_up_warning_names_the_setting_and_not_its_value(monkeypatch):
    problem = _start_up_message(monkeypatch, "MCP_WRITES_ENABLED", "misplaced-text")
    assert problem.level == WARNING
    assert "MCP_WRITES_ENABLED" in problem.msg
    assert "misplaced-text" not in f"{problem.msg} {problem.hint}"


@pytest.mark.django_db
def test_the_readiness_warning_names_the_setting_and_not_its_value(monkeypatch):
    monkeypatch.setenv("JURISTID_DB_ROLE_ENFORCE", "misplaced-text")
    report = deployment.readiness_report()
    said = [line for line in report.warnings if "JURISTID_DB_ROLE_ENFORCE" in line]
    assert len(said) == 1
    assert "misplaced-text" not in said[0]
    assert not any("JURISTID_DB_ROLE_ENFORCE" in problem for problem in report.problems)


@pytest.mark.django_db
def test_the_check_command_still_succeeds(monkeypatch):
    monkeypatch.setenv("MCP_WRITES_ENABLED", "misplaced-text")
    out, err = io.StringIO(), io.StringIO()
    call_command("check", fail_level="ERROR", stdout=out, stderr=err)
    assert "juristid.W015" in err.getvalue()
    assert "misplaced-text" not in out.getvalue() + err.getvalue()

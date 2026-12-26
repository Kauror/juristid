"""With the database down, the status command still lists every check."""

from __future__ import annotations

import pytest
from django.db import OperationalError

from app.core import production_status as status_module


def _down(*args: object) -> status_module.CheckResult:
    raise OperationalError("connection refused")


def _nightly_cycle() -> status_module.CheckResult:
    return _down()


def _backup_set() -> status_module.CheckResult:
    return _down()


def test_every_check_is_listed_as_not_made(monkeypatch) -> None:
    monkeypatch.setattr(
        status_module,
        "CHECKS",
        (_nightly_cycle, _backup_set, lambda: status_module.CheckResult("files", "Files", True)),
    )
    monkeypatch.setattr(status_module, "_database_answers", lambda: False)

    report = status_module.production_status()

    assert [check.ok for check in report.checks] == [False, False, True]
    assert not report.ok
    assert "not checked" in report.checks[1].detail
    assert "connection refused" not in report.checks[1].detail
    # Neither PASS nor FAIL, so the host's monitor sends one message for the
    # outage and none for each row, and keeps the state it has of every row.
    lines = status_module.render(report)
    assert [line.split("  ")[0] for line in lines[:3]] == [
        "Nightly cycle",
        "Backup set (L2)",
        "Files",
    ]
    assert [line.endswith("NOT CHECKED") for line in lines[:3]] == [True, True, False]
    assert lines[-1].split() == ["Overall", "INCOMPLETE"]


@pytest.mark.django_db
def test_a_check_not_made_carries_the_name_of_its_own_answer() -> None:
    assert set(status_module.NAMES) == {check.__name__ for check in status_module.CHECKS}
    for check in status_module.CHECKS:
        answer = check()
        assert status_module.NAMES[check.__name__] == (answer.key, answer.label.split(":")[0])


@pytest.mark.django_db
def test_a_broken_query_on_a_working_database_is_still_raised(monkeypatch) -> None:
    monkeypatch.setattr(status_module, "CHECKS", (_down,))
    with pytest.raises(OperationalError):
        status_module.production_status()

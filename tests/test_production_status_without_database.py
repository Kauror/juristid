"""With the database down, the status command still lists every check."""

from __future__ import annotations

import pytest
from django.db import OperationalError

from app.core import production_status as status_module


def _down() -> status_module.CheckResult:
    raise OperationalError("connection refused")


def test_every_check_is_listed_as_not_made(monkeypatch) -> None:
    monkeypatch.setattr(
        status_module,
        "CHECKS",
        (_down, _down, lambda: status_module.CheckResult("files", "Files", True)),
    )
    monkeypatch.setattr(status_module, "_database_answers", lambda: False)

    report = status_module.production_status()

    assert [check.ok for check in report.checks] == [False, False, True]
    assert not report.ok
    assert "not checked" in report.checks[1].detail
    assert "connection refused" not in report.checks[1].detail


@pytest.mark.django_db
def test_a_broken_query_on_a_working_database_is_still_raised(monkeypatch) -> None:
    monkeypatch.setattr(status_module, "CHECKS", (_down,))
    with pytest.raises(OperationalError):
        status_module.production_status()

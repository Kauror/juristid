"""A day that does not exist gets the one line that says so, and a missing day its own."""

from __future__ import annotations

import pytest

from app.intelligence.enums import EffectiveDateKind
from app.intelligence.forms import EffectiveDateForm
from app.workflow.enums import DatePrecision

pytestmark = pytest.mark.django_db


def _errors(typed: str) -> list[str]:
    form = EffectiveDateForm(
        {
            "kind": EffectiveDateKind.KNOWN_DATE.value,
            "precision": DatePrecision.EXACT.value,
            "exact_date": typed,
        }
    )
    form.is_valid()
    return list(form.errors.get("exact_date", []))


def test_an_impossible_day_is_not_also_called_missing() -> None:
    [message] = _errors("31.11.2026")
    assert "novembris on 30 päeva" in message
    assert _errors("") == ["Täpne kuupäev on puudu."]

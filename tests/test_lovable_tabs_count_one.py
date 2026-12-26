"""One day is «1 päev» and one field «1 väli» on the Lovable tabs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string


def _status(fields: int) -> str:
    return render_to_string(
        "core/lovable/ulevaade.html",
        {"status": SimpleNamespace(pending_review_operational=fields)},
    )


@pytest.mark.parametrize(("fields", "words"), [(1, "1 väli."), (3, "3 välja.")])
def test_the_fields_waiting_are_counted_in_the_right_form(fields, words) -> None:
    assert f"Ülevaatust ootab {words}" in _status(fields)


@pytest.mark.parametrize(("days", "words"), [(1, "1 päev ·"), (4, "4 päeva ·")])
def test_the_days_waiting_are_counted_in_the_right_form(days, words) -> None:
    item = SimpleNamespace(age_days=days, nights_pending=2)
    body = render_to_string(
        "core/lovable/ootel.html", {"page": SimpleNamespace(items=[item], total=1, hidden=0)}
    )
    assert words in body

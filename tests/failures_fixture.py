"""Made-up failures for the Haldus → Vead page: its tests, and a picture of it."""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.utils import timezone

from app.core import failures
from app.core.models import RecordedFailure


def failure(**changes: Any) -> failures.Failure:
    values: dict[str, Any] = {
        "at": timezone.now().isoformat(),
        "page": "haldus:ai_helpers",
        "route": "haldus:ai_helpers_run",
        "method": "POST",
        "reason": "NO_KEY",
        "error_type": "NoModelKey",
        "place": "app/register_watch/ai_call.py:make_client",
        "line": 113,
        "service": "ai_helper_valdkond",
        "role": "DEPARTMENT_HEAD",
        "release": "0123456789abcdef",
    }
    return failures.Failure(**{**values, **changes})


def seed(matters: list[Any]) -> None:
    now = timezone.now()

    def ago(**delta: int) -> str:
        return (now - dt.timedelta(**delta)).isoformat()

    failures.store([failure(at=ago(minutes=40)), failure(at=ago(minutes=38))])
    teema: dict[str, Any] = {
        "page": "matters:matter_registers",
        "route": "register_watch:decide",
        "reason": "TIMEOUT",
        "error_type": "DeadlineExceeded",
        "place": "app/register_watch/sources/http.py:_late",
        "line": 384,
        "service": "register",
        "role": "SPECIALIST",
    }
    for days, matter in enumerate(matters, start=2):
        failures.store([failure(**teema, at=ago(days=days), matter_id=str(matter.pk))])
    page: dict[str, Any] = {
        "page": "reporting:overview",
        "route": "reporting:overview",
        "method": "GET",
        "reason": "PROGRAM",
        "error_type": "KeyError",
        "place": "app/reporting/views.py:overview",
        "line": 214,
        "service": "",
    }
    failures.store([failure(**page, at=ago(days=6), role="READER", release="fedcba9876543210")] * 3)
    # Everything but today's was stored when it happened.
    for row in RecordedFailure.objects.filter(last_at__lt=now - dt.timedelta(days=1)):
        RecordedFailure.objects.filter(pk=row.pk).update(stored_at=row.last_at)

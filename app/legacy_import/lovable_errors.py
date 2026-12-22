"""What Lovable has wrong about a Teema, as the rail says it (owner KO, 22.12.2026).

Lovable owns the title, `Õigusakt` and `Saabunud` of a synchronised Teema, and
Juristid keeps what it receives. A confirmed error is noted beside the Teema
(`LovableFieldError`) for exactly as long as the Teema still carries it: the note
is compared with the stored value at every reading, so it cannot outlive the error.
"""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING

from app.legacy_import.lovable_sync_models import LovableErrorField, LovableFieldError

if TYPE_CHECKING:
    from app.matters.models import Matter


def still_wrong(matter: Matter, field: str, wrong: str) -> bool:
    """Whether the Teema carries the wrong value now."""
    if field == LovableErrorField.TITLE:
        # Whole words: «määru» is wrong, and also the beginning of «määrus».
        return re.search(rf"(?<!\w){re.escape(wrong)}(?!\w)", matter.title) is not None
    if field == LovableErrorField.LEGAL_ACT:
        return ", ".join(row.label_et for row in matter.legal_instruments.all()) == wrong
    if field == LovableErrorField.RECEIVED:
        return matter.received_date is not None and matter.received_date.isoformat() == wrong
    return False


def error_lines(matter: Matter) -> list[str]:
    """One line for each error that still stands; one query on a Teema without any."""
    return [
        _line(error)
        for error in LovableFieldError.objects.filter(matter=matter)
        if still_wrong(matter, error.field, error.wrong)
    ]


def _line(error: LovableFieldError) -> str:
    if error.field == LovableErrorField.TITLE:
        return f"Pealkirjas «{error.wrong}», õige «{error.right}»"
    if error.field == LovableErrorField.LEGAL_ACT:
        return f"Õigusakt «{error.wrong}», õige «{error.right}»"
    return f"Saabunud {_day(error.wrong)}, õige {_day(error.right)}"


def _day(value: str) -> str:
    day = datetime.date.fromisoformat(value)
    return f"{day.day}.{day.month}.{day.year}"

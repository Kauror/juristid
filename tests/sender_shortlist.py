"""The chips a reader is offered as `Saatja`, as the sender controls slice them."""

from __future__ import annotations

from typing import Any

from app.matters.organisation_fields import read_organisation_choices


def sender_shortlist(viewer: Any) -> list[Any]:
    shortlist, _tail = read_organisation_choices(viewer).shortlist_and_tail()
    return shortlist

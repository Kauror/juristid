"""Turning extraction states into Estonian a lawyer can act on.

Filters rather than a context variable, because the state appears in a table row
inside a loop and the alternative is annotating every list query in three views
with the same mapping.

The mapping itself lives in `app.documents.preview` so the detail page and the
list say the same words. Two places deciding what `FAILED` looks like is how a
document reads "Ebaõnnestus" on one screen and "Teksti ei õnnestunud eraldada"
on the next.
"""

from __future__ import annotations

from django import template

from app.documents.enums import ExtractionState
from app.documents.preview import STATE_LABELS, STATE_TONES, describe_state

register = template.Library()


@register.filter
def extraction_label(state: str) -> str:
    """The page's own words for a state, else the enum's label — never its value.

    The fallback is the enum's label rather than the raw value, so a state added
    to `ExtractionState` without a line in `STATE_LABELS` still reads as Estonian
    rather than as `INTAKE_READ` did on the version table (DX-6).
    """
    if state == ExtractionState.PENDING:
        # Not «ootel» while nothing will read it (audit FUNB-05).
        return describe_state(state)[0]
    if state in STATE_LABELS:
        return STATE_LABELS[state]
    try:
        return str(ExtractionState(state).label)
    except ValueError:
        return state


@register.filter
def extraction_tone(state: str) -> str:
    if state == ExtractionState.PENDING:
        return describe_state(state)[1]
    return STATE_TONES.get(state, "quiet")

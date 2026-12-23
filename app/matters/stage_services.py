"""Moving a Teema's `Hetkeseis`: the stage episodes and the locked move under every
stage change.

A move to a stage that closes the Teema is not here: `change_stage` and
`stage_transition` are in `app/matters/closure_services.py`, with the closure they
may lead to. The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.operations import pin_stage_episode
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.enums import (
    MatterOrigin,
    StageEpisodeOrigin,
)
from app.matters.locks import (
    lock_matter_for_write,
)
from app.matters.models import (
    Matter,
    MatterStageEpisode,
)
from app.matters.source_ownership import refuse_source_owned_change
from app.workflow.stage_flow import is_terminal as is_terminal_stage


def current_stage_episode(matter: Any) -> MatterStageEpisode | None:
    """The `Hetkeseis` period this Matter is in now, or ``None``."""
    return MatterStageEpisode.objects.filter(
        matter_id=getattr(matter, "pk", matter), is_current=True
    ).first()


def _episode_origin_for_creation(origin: str) -> str:
    """A Matter created here records its first period; an imported one found it."""
    return (
        StageEpisodeOrigin.RECORDED
        if origin == MatterOrigin.NATIVE
        else StageEpisodeOrigin.IMPORTED
    )


def _open_stage_episode(*, matter: Matter, stage: Any, origin: str, at: Any) -> MatterStageEpisode:
    """Start a new period — always a new row, never an old one reopened."""
    last = (
        MatterStageEpisode.objects.filter(matter=matter)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return MatterStageEpisode.objects.create(
        matter=matter,
        stage=stage,
        sequence=(last or 0) + 1,
        origin=origin,
        started_at=at if origin == StageEpisodeOrigin.RECORDED else None,
        is_current=True,
    )


def _turn_stage_episode(
    *, matter: Matter, stage: Any, origin: str
) -> tuple[MatterStageEpisode | None, MatterStageEpisode | None]:
    """End the current period and begin the next one. The caller holds the Matter's lock.

    Returns ``(outgoing, incoming)``; either may be ``None`` — no period was
    current, or the move is to no stage at all.
    """
    now = timezone.now()
    outgoing = (
        MatterStageEpisode.objects.select_for_update(no_key=True)
        .filter(matter=matter, is_current=True)
        .first()
    )
    if outgoing is not None:
        # **The act and the move in one save belong to the period the act was
        # done in** (docs/adr/0131 §5). Pinned before the period ends, so every
        # row this save writes — before this call or after it — names it.
        pin_stage_episode(matter.pk, outgoing.pk)
        outgoing.is_current = False
        # An importer's move is a fact about the register, not a moment this
        # system saw: its end is as unknown as its start.
        outgoing.ended_at = now if origin == StageEpisodeOrigin.RECORDED else None
        outgoing.save(update_fields=["is_current", "ended_at", "updated_at"])

    incoming = None
    if stage is not None:
        incoming = _open_stage_episode(matter=matter, stage=stage, origin=origin, at=now)
        if outgoing is None:
            # Nothing was current, so there is no earlier period to have done
            # the work in: a first `Hetkeseis` chosen together with an act binds
            # the act to the period it opens (docs/adr/0131 §5).
            pin_stage_episode(matter.pk, incoming.pk)
    return outgoing, incoming


@dataclass
class StageMove:
    """What one `change_stage` did. ``moved`` is False for the same stage again."""

    moved: bool = False
    outgoing: MatterStageEpisode | None = None
    incoming: MatterStageEpisode | None = None
    #: Whether the new stage ends the Matter and the Matter was still open.
    closes: bool = False


#: What an ordinary `Hetkeseis` change on a closed Matter is told (RULE-03).
#: One sentence for every door that reaches it — the header, `Muuda teemat`, a
#: crafted POST — and shown on `Muuda teemat` beside a closed file's stage.
CLOSED_MATTER_STAGE_REFUSAL = "Suletud teema hetkeseisu ei saa muuta. Ava teema esmalt uuesti."


def _move_stage(
    *,
    matter: Matter,
    stage: Any,
    actor: Any,
    origin: str,
    provenance: dict[str, Any] | None = None,
) -> StageMove:
    """Matter.stage, the period it ends, the period it starts and the event — one write.

    The row is locked and its stage re-read under the lock: «is this a move at
    all» is a question about the committed row, never about the instance the
    caller fetched before somebody else's save.

    **A closed Matter stays in the period it was closed in** (docs/adr/0131
    §12). Its stage moves only through `Ava uuesti` —
    `reopen_matter_into_stage`, which moves it and reopens the file in one act —
    so a move here on a closed row is refused: from a stale tab that still
    showed the file open, from `Muuda teemat`, from a crafted POST. Clearing the
    stage is a move. The same stage again is not, so a correction of anything
    else on a closed file, whose form posts the stage it holds, still saves.
    Decided on the locked row, after any closure that committed first.
    """
    locked = lock_matter_for_write(matter.pk)
    if not locked.is_open and locked.stage_id != getattr(stage, "pk", None):
        raise DomainError(CLOSED_MATTER_STAGE_REFUSAL)
    if locked.stage_id != getattr(stage, "pk", None):
        # Lovable's `hetkeseis` on a synchronised Teema (audit 2026-11-11
        # TL-01) — whichever surface moves it: the header, `Muuda teemat`, a
        # composer's `Uus hetkeseis`. The same stage again is not a move.
        refuse_source_owned_change(locked, "stage", actor=actor)
    return _move_locked_stage(
        locked=locked,
        matter=matter,
        stage=stage,
        actor=actor,
        origin=origin,
        provenance=provenance,
    )


def _move_locked_stage(
    *,
    locked: Matter,
    matter: Matter,
    stage: Any,
    actor: Any,
    origin: str,
    provenance: dict[str, Any] | None = None,
) -> StageMove:
    """The move itself, on a row the caller has locked and judged.

    No open-or-closed question: `_move_stage` asks it for every ordinary move,
    and `reopen_matter_into_stage` — the one act allowed to move a closed
    file's stage — calls this directly with the row it locked. Nothing else
    should.

    ``provenance`` — who moved it when no person did (the Lovable
    synchronisation's run, docs/adr/0213 §10.9) — is written nested on the
    event, so it can never shadow a key of the move itself.
    """
    previous = locked.stage
    if previous == stage:
        matter.stage = previous
        return StageMove()

    outgoing, incoming = _turn_stage_episode(matter=locked, stage=stage, origin=origin)
    matter.stage = stage
    matter.save(update_fields=["stage", "updated_at"])

    record_change_event(
        event_type=ChangeEventType.MATTER_STAGE_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=getattr(stage, "label_et", "") or "",
        # The boundary itself belongs to the period it opens — or, moving to no
        # stage at all, to the one it ends.
        stage_episode=incoming if incoming is not None else outgoing,
        payload={
            "from_label": getattr(previous, "label_et", None),
            "to_label": getattr(stage, "label_et", None),
            # **The stable keys, beside the labels.** A label is what a reader
            # saw and is the department's to reword — version 2.0 of the
            # vocabulary reworded three of them without moving a row — so a
            # later surface that had to answer «which stage was this» from the
            # history could only match on a string that is allowed to change.
            # `Menetluse kulg` is that surface, and it is why these two keys
            # exist: an event written from here on says exactly which stage,
            # and the labels stay because they are what the audit history reads
            # as (docs/adr/0092 §12, app/workflow/reference_stages.py).
            #
            # Additive and nothing is backfilled: rows written before this
            # carry labels alone and are resolved through the vocabulary, which
            # is the honest reading of what they recorded.
            "from_key": getattr(previous, "key", None),
            "to_key": getattr(stage, "key", None),
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return StageMove(
        moved=True,
        outgoing=outgoing,
        incoming=incoming,
        closes=locked.is_open and is_terminal_stage(getattr(stage, "key", None)),
    )


def ensure_current_stage_episode(*, matter: Matter) -> MatterStageEpisode | None:
    """Give an active Matter holding a stage a current period, if it has none.

    Only a Matter that held its stage before periods existed can lack one —
    every write since opens a period with the stage it writes. Its period began
    at a moment nobody recorded, so it carries no start (`CARRIED_OVER`) rather
    than the moment this happened to be asked (docs/adr/0131 §3).
    """
    if matter.stage_id is None:
        return None
    current = current_stage_episode(matter)
    if current is not None:
        return current
    return _open_stage_episode(
        matter=matter, stage=matter.stage, origin=StageEpisodeOrigin.CARRIED_OVER, at=None
    )

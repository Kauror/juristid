"""What happened inside each phase of «Menetluse kulg» (owner, 2026-11-23).

Learned from the Riigikogu's own «Menetluskäik»: a phase is not one point but a
stretch with things happening in it. Three additions to the strip, all read off
what the page already has:

1. **Event dots.** Each phase carries the dated acts of `Tegevused` done while
   the file was in a `Hetkeseis` of that phase — a `Menetluse areng`, a sent
   opinion, a `Kaasamine`, a `Märge` — drawn as small dots on the connector
   after the phase (before it, for the last phase and one dated ahead), each
   with its date and what it was in a tooltip.
2. **Year markers.** The year is written above the first item of each year
   on the strip, so a long strip says where 2026 begins without every date
   repeating it.
3. **The phase opens its acts.** «N tegevust» under a phase links to that
   period's group in `Tegevused` (`#etapp-<key>`), which the page opens and
   scrolls to: the decisions, files and links are there already.

Nothing here reads the database: the groups are the page's own
`EpisodeTimeline`, so the dots are exactly the rows the reader may see.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from django.utils import timezone

from app.core.dates import format_estonian_date
from app.matters.episode_timeline import EpisodeTimeline, is_period_boundary
from app.matters.legal_process import RailStep

#: At most this many dots per phase; the link says how many there are.
MAX_DOTS = 8


def _is_expectation(item: Any) -> bool:
    """Whether a `Tegevused` row is something expected rather than something done.

    A watched date (`Oluline tähtaeg`, an estimated or planned commencement) and
    a commencement are drawn on the rail as their own markers already; a row
    dated ahead of today (`ChronologyMilestone.ahead`) has not happened. Neither
    is an act of the phase, and counting them drew future commencements as dots
    before the year they fall in (owner, 2026-11-23).
    """
    from app.intelligence.models import MatterEffectiveDate, MatterImportantDate

    if isinstance(item.record, (MatterImportantDate, MatterEffectiveDate)):
        return True
    milestone = item.milestone
    return milestone is not None and milestone.ahead


def _what(item: Any) -> str:
    """A short name for one act, for the dot's tooltip."""
    development = item.procedural_development
    if development is not None:
        return str(getattr(development, "title", "") or "Menetluse areng")
    if item.submission is not None:
        return "Koja arvamus saadetud"
    position = item.external_position
    if position is not None:
        return str(getattr(position, "title", "") or "Väline seisukoht")
    if item.milestone is not None:
        return str(getattr(item.milestone, "what", "") or "")
    if item.is_entry:
        return item.entry_gist or str(getattr(item.entry, "title", "") or "Märge")
    return ""


@dataclasses.dataclass(frozen=True)
class PhaseActs:
    anchor: str
    count: int
    #: ``(date, what, row key)``: the key makes the dot a link to its own row
    #: in `Tegevused` (``?kirje=<key>#kaik-<key>-rida``, owner 2026-12-16).
    dots: tuple[tuple[str, str, str], ...]
    #: The bounded read did not reach every act of these periods: «+».
    partial: bool = False


def acts_by_phase(timeline: EpisodeTimeline | None, pattern: Any) -> dict[str, PhaseActs]:
    """Each phase's acts, from the page's grouped `Tegevused`, newest group's anchor."""
    if timeline is None or pattern is None:
        return {}
    now = timezone.now()
    gathered: dict[str, list[tuple[Any, str, str]]] = {}
    anchors: dict[str, str] = {}
    unread: set[str] = set()
    for group in timeline.groups:
        episode = group.episode
        stage = getattr(episode, "stage", None)
        if stage is None:
            continue
        phase = pattern.phase_for_stage(stage.key)
        if not phase:
            continue
        # Groups come newest first: the first seen is the latest period.
        anchors.setdefault(phase, group.dom_id)
        if group.partial:
            unread.add(phase)
        for item in group.items:
            if is_period_boundary(item) or _is_expectation(item):
                continue
            if item.occurred_at is not None and item.occurred_at > now:
                continue
            what = _what(item)
            if not what:
                continue
            gathered.setdefault(phase, []).append((item.occurred_at, what, item.row_key))
    result: dict[str, PhaseActs] = {}
    for phase, acts in gathered.items():
        acts.sort(key=lambda pair: pair[0])
        dots = tuple(
            (format_estonian_date(timezone.localtime(when).date()) if when else "", what, key)
            for when, what, key in acts[-MAX_DOTS:]
        )
        result[phase] = PhaseActs(
            anchor=anchors[phase], count=len(acts), dots=dots, partial=phase in unread
        )
    return result


def with_acts_and_years(steps: list[RailStep], acts: dict[str, PhaseActs]) -> list[RailStep]:
    """The strip's steps with their phase acts and a year where the year changes."""
    today = timezone.localdate()
    drawn: list[RailStep] = []
    year = None
    for position, step in enumerate(steps, start=1):
        changes: dict[str, Any] = {}
        if step.sort_on is not None and step.sort_on.year != year:
            year = step.sort_on.year
            changes["year_label"] = str(year)
        phase = acts.get(step.key) if step.is_phase else None
        if phase is not None:
            changes["acts_anchor"] = phase.anchor
            changes["acts_count"] = phase.count
            changes["acts_partial"] = phase.partial
            changes["acts"] = phase.dots
            is_last = position == len(steps)
            if is_last or (step.sort_on is not None and step.sort_on > today):
                # A phase dated ahead (`Jõustumine 1.1.2027`) whose acts already
                # happened: the dots go on the segment leading *to* it, not after
                # it, where they read as still to come (KO 17.12.2026, 2026_262).
                # The last item has no segment after it at all, whatever its date:
                # its dots stood in a row past the end of the line (KO 28.12.2026,
                # 2026_4). «N tegevust» stays under the phase, and is all there is
                # when the strip has no segment.
                if drawn:
                    before = drawn[-1]
                    drawn[-1] = dataclasses.replace(before, acts=(*before.acts, *phase.dots))
                changes["acts"] = ()
        drawn.append(dataclasses.replace(step, **changes) if changes else step)
    return drawn

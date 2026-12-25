"""`get_opinion_outcomes`: how many of koda's opinions and proposals were taken into account.

The module's own tool, the one it does not share with the MCP server (docs/adr/0260 and 0264,
amendments 25.12.2026): ChatGPT's connector is not offered it. It counts nothing itself. The
numbers are those of Statistika's «Koja arvamuste arvestamine» and «Koja ettepanekute
arvestamine», read through the page's functions, so the two always show the same. The page's
limits hold here too: the department only, never one lawyer; opinions sent in
`outcomes.SINCE_YEAR` or later; only while the helper is on for the whole department.

What is not counted is said in words and given no number, so it can never be read as 0.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.ai_helpers.enums import Verdict
from app.ai_helpers.outcomes import SINCE_YEAR
from app.mcp_server.schemas import IsoDate, StrictArguments
from app.mcp_server.server import ToolSpec
from app.reporting import proposal_outcomes
from app.reporting.opinion_views import figures_for

NAME = "get_opinion_outcomes"

COUNTED, NOT_COUNTED, NOT_AVAILABLE = "counted", "not_counted", "not_available"

BEFORE = (
    f"What became of koda's proposals is counted only for opinions sent in {SINCE_YEAR} or later. "
    "For this period it is not counted: say so, and never say 0."
)
SWITCHED_OFF = "These figures are not available at the moment. Say so, and never say 0."
NOTE = (
    "Statistika's own figures, from the lawyers' answers to «Kas arvestati?». An opinion or a "
    "Teema is taken into account when at least one of its proposals is answered «Jah» or "
    "«Osaliselt», and not taken into account only when every one is answered «Ei». "
    "result_unknown is neither a success nor a refusal: a lawyer has not answered yet, or the "
    "opinion's text has not been read."
)
NOBODY_ANSWERED = (
    "No lawyer has answered «Kas arvestati?» for this period yet. The zeros mean that, not that "
    "nothing was taken into account: say so in the answer."
)
PART_OF_PERIOD = f"Only the opinions sent from 1.1.{SINCE_YEAR} on are counted here: say so."


class Arguments(StrictArguments):
    period: Annotated[
        Literal["3m", "6m", "12m"] | None,
        Field(description="A rolling period: 3m, 6m or 12m (default 12m)."),
    ] = None
    year: Annotated[
        int | None,
        Field(ge=2011, le=2100, description="A calendar year instead of a rolling period."),
    ] = None
    start: Annotated[
        IsoDate | None,
        Field(alias="from", description="Custom period start, YYYY-MM-DD; give with to."),
    ] = None
    end: Annotated[
        IsoDate | None,
        Field(alias="to", description="Custom period end, YYYY-MM-DD, inclusive; give with from."),
    ] = None


def _tally(tally: proposal_outcomes.Tally) -> dict[str, Any]:
    counts = {part.key: part.count for part in tally.parts}
    return {
        "what": tally.label,
        "total": tally.total,
        "taken_into_account": counts[proposal_outcomes.TAKEN],
        "not_taken_into_account": counts[proposal_outcomes.NOT_TAKEN],
        "result_unknown": counts[proposal_outcomes.UNKNOWN],
        "without_proposals": counts[proposal_outcomes.NO_PROPOSALS],
    }


def _proposals(block: proposal_outcomes.Block) -> dict[str, Any]:
    marks = {line.key: line.count for line in block.outcomes}
    return {
        "total": block.total,
        "answered": block.counted,
        "not_answered": block.total - block.counted,
        "yes": marks[Verdict.YES],
        "partly": marks[Verdict.PARTLY],
        "no": marks[Verdict.NO],
    }


def read(readers: Any, user: Any, arguments: Mapping[str, Any]) -> dict[str, Any]:
    params = readers.statistics_period_params(
        user,
        period=arguments.get("period"),
        year=arguments.get("year"),
        start=arguments.get("from"),
        end=arguments.get("to"),
    )
    if not proposal_outcomes.department_wide():
        return {"status": NOT_AVAILABLE, "note": SWITCHED_OFF}
    found = figures_for(user, params)
    period = found.period
    answer: dict[str, Any] = {
        "status": COUNTED,
        "period": {
            "label": period.label,
            "from": period.start.isoformat(),
            "to": period.end.isoformat(),
        },
    }
    if period.end.year < SINCE_YEAR:
        return {**answer, "status": NOT_COUNTED, "note": BEFORE}
    success = proposal_outcomes.success(found.facts, period)
    block = proposal_outcomes.block(user, period, lambda **_: "")
    notes = [NOTE]
    if period.start.year < SINCE_YEAR:
        answer["period"]["counted_from"] = dt.date(SINCE_YEAR, 1, 1).isoformat()
        notes.append(PART_OF_PERIOD)
    tallies = success.tallies if success is not None else []
    answered = any(
        part.count
        for tally in tallies
        for part in tally.parts
        if part.key in (proposal_outcomes.TAKEN, proposal_outcomes.NOT_TAKEN)
    ) or bool(block and block.counted)
    if tallies and not answered:
        notes.append(NOBODY_ANSWERED)
    if tallies and block is None:
        notes.append("No proposal has been listed for this period yet.")
    if not tallies:
        notes.append("No opinion was sent in the part of the period that is counted.")
    return {
        **answer,
        "opinions_and_teemad": [_tally(tally) for tally in tallies],
        "proposals": _proposals(block) if block is not None else None,
        "note": " ".join(notes),
    }


SPEC = ToolSpec(
    name=NAME,
    title="What became of koda's opinions",
    description=(
        "How many of koda's sent opinions, of the Teemad they were sent on, and of the proposals "
        "in them were taken into account («arvesse võetud», «arvestati», «läks läbi»): the figures "
        "of Statistika's «Koja arvamuste arvestamine» and «Koja ettepanekute arvestamine». "
        "Period: 3m, 6m, 12m (default), a calendar year, or from and to. Only opinions sent in "
        f"{SINCE_YEAR} or later are counted. Department figures only: they cannot be narrowed to a "
        "lawyer, a Valdkond, an addressee or a sender. Read-only."
    ),
    arguments=Arguments,
    output=BaseModel,
    invoking="",
    invoked="",
    read=read,
)

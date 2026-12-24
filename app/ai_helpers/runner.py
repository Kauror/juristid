"""Running the helpers that are on (docs/adr/0255 §6).

Each helper registers one function in `RUNNERS`. `run` calls it only while the
helper's switch is on, with the switch (its scope) and how many items it may
take; a helper that fails is that helper's failure, never the others'.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.ai_helpers import spend, switches
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch
from app.core import failures, outbound
from app.register_watch.sources import http

logger = logging.getLogger(__name__)

#: What «Käivita kohe» on the Haldus page may take at most (`background`).
NOW_LIMIT = 5
#: The helpers the nightly `ai-helpers` step runs: the LimeSurvey matching is not one of
#: them, it runs inside the `survey-stats` step, which has the LimeSurvey login (ADR 0255
#: amendment 14.12.2026).
NIGHTLY = (
    Helper.VALDKOND,
    Helper.KODA_SAID,
    Helper.BILL_CHANGES,
    Helper.ADDRESSEES,
    # Before the two that download from the Riigikogu: it reads nothing outside, takes
    # seconds a Teema, and only asks about Teemad of the last two weeks.
    Helper.PAST_POSITIONS,
    Helper.POSITIONS,
    Helper.OUTCOMES,
)
#: No request is started with less of the step's time left than this: it would be cut
#: off half-way, and may still be paid for.
LEAST_SECONDS = 60.0
#: A request that failed with no more than this left was cut off by the step's time.
CUT_SECONDS = 5.0

OFF = "väljas"
NOT_BUILT = "pole veel ehitatud"
FAILED = "ebaõnnestus"
DONE = "tehtud"


@dataclass
class Result:
    helper: str
    state: str = DONE
    #: Items considered, sent to the model, proposals kept, answers that failed a check,
    #: and model failures.
    considered: int = 0
    sent: int = 0
    kept: int = 0
    rejected: int = 0
    failed: int = 0
    notes: list[str] = field(default_factory=list)
    #: The night's spending limit stopped this helper before it had asked about everything.
    stopped: bool = False
    #: The nightly step's time ran out before this helper was through, and how many of
    #: tonight's items wait for the next night because of it. Never a failure, never a try.
    out_of_time: bool = False
    waiting: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "helper": self.helper,
            "state": self.state,
            "considered": self.considered,
            "sent": self.sent,
            "kept": self.kept,
            "rejected": self.rejected,
            "failed": self.failed,
            "stopped": self.stopped,
            "out_of_time": self.out_of_time,
            "waiting": self.waiting,
        }


#: ``helper → runner(switch, limit, dry_run, model) -> Result``; filled by each helper's module.
Runner = Callable[[HelperSwitch, int, bool, Any], Result]
RUNNERS: dict[str, Runner] = {}


def register(helper: str) -> Callable[[Runner], Runner]:
    def wrap(function: Runner) -> Runner:
        RUNNERS[helper] = function
        return function

    return wrap


#: ``helper → panel() -> dict``: what the Haldus page shows of its results (a ``template`` key
#: names the partial).
PANELS: dict[str, Callable[[], dict[str, Any]]] = {}


def panel(helper: str) -> Callable[[Callable[[], dict[str, Any]]], Callable[[], dict[str, Any]]]:
    def wrap(function: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
        PANELS[helper] = function
        return function

    return wrap


#: The spending limit of the run going on (`spend.Gate` at night, else no limit).
_gate: spend.Gate | spend.Open = spend.Open()


def may_ask(result: Result) -> bool:
    """Whether ``result``'s helper may send its next request; if not, marks it stopped by
    the spending limit or out of the step's time."""
    if not _gate.allows():
        if not result.stopped:
            result.stopped = True
            result.notes.append(spend.STOPPED)
        return False
    left = http.remaining()
    if left is not None and left < LEAST_SECONDS:
        _time_over(result)
        return False
    return True


def cut_short(result: Result, error: Exception | None = None) -> bool:
    """Whether what just failed was cut off by the step's time (ADR 0231), not by the
    model or the register: the item then waits for the next night and uses up no try."""
    from app.riigikogu.client import OutOfTime

    left = http.remaining()
    if left is None or not (isinstance(error, OutOfTime) or left <= CUT_SECONDS):
        return False
    _time_over(result)
    return True


def _time_over(result: Result) -> None:
    if not result.out_of_time:
        result.out_of_time = True
        result.notes.append(http.OUT_OF_TIME)


def leave(result: Result, items: int) -> None:
    """``items`` of tonight's were not reached: counted as waiting when time ran out."""
    if result.out_of_time:
        result.waiting += items


def is_nightly() -> bool:
    """Whether the run going on is the nightly step's (under the night's spending limit)."""
    return isinstance(_gate, spend.Gate)


def _load() -> None:
    """Import the helpers' modules so their runners are registered."""
    import importlib

    for name in (
        "valdkond",
        "koda_said",
        "bill_changes",
        "survey_match",
        "addressees",
        "positions",
        "outcomes",
        # The «AI» tab section, decisions and Haldus panel of «Koja ettepanekute arvestamine».
        "outcomes_teema",
        "past_positions",
    ):
        try:
            importlib.import_module(f"app.ai_helpers.{name}")
        except ModuleNotFoundError as error:
            if error.name != f"app.ai_helpers.{name}":
                raise


def not_running(helper: str) -> str:
    """Why ``helper`` would not run here (`OFF`, `NOT_BUILT`), or ""."""
    _load()
    # A copy of the live data brings its switches along; only the live instance asks a model.
    if not switches.switch_for(helper).enabled or outbound.is_closed():
        return OFF
    return "" if helper in RUNNERS else NOT_BUILT


def run_one(
    helper: str, *, limit: int | None = None, dry_run: bool = False, model: Any = None
) -> Result:
    refused = not_running(helper)
    if refused:
        return Result(helper, state=refused)
    switch, runner = switches.switch_for(helper), RUNNERS[helper]
    take = min(int(limit), int(switch.batch_size)) if limit else int(switch.batch_size)
    try:
        return runner(switch, take, dry_run, model)
    except Exception as error:  # one helper's failure is never the others'
        logger.exception("ai helper %s failed", helper)
        failures.note(error=error)
        return Result(helper, state=FAILED)


def run(
    helper: str | None = None,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    nightly: bool = False,
) -> list[Result]:
    """Every helper that is on (or ``helper``). ``nightly``: the nightly step's helpers
    only (`NIGHTLY`), under the night's spending limit (`spend.Gate`)."""
    global _gate
    helpers: list[str]
    if nightly:
        helpers = [str(h) for h in NIGHTLY if not helper or h == helper]
    else:
        helpers = [helper] if helper else list(Helper.values)
    previous, _gate = _gate, (spend.Gate() if nightly else spend.Open())
    try:
        return [run_one(h, limit=limit, dry_run=dry_run) for h in helpers]
    finally:
        _gate = previous

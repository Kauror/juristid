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
from app.core import outbound

logger = logging.getLogger(__name__)

#: What «Käivita kohe» on the Haldus page may take at most: a request has 120 s.
NOW_LIMIT = 5
#: The helpers the nightly `ai-helpers` step runs: the LimeSurvey matching is not one of
#: them, it runs inside the `survey-stats` step, which has the LimeSurvey login (ADR 0255
#: amendment 14.12.2026).
NIGHTLY = (
    Helper.VALDKOND,
    Helper.KODA_SAID,
    Helper.BILL_CHANGES,
    Helper.ADDRESSEES,
    Helper.POSITIONS,
    Helper.OUTCOMES,
    # Last: a new Teema's earlier positions wait a night more sooner than the others.
    Helper.PAST_POSITIONS,
)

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
    """Whether ``result``'s helper may send its next request; marks it stopped if not."""
    if _gate.allows():
        return True
    if not result.stopped:
        result.stopped = True
        result.notes.append(spend.STOPPED)
    return False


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


def run_one(
    helper: str, *, limit: int | None = None, dry_run: bool = False, model: Any = None
) -> Result:
    _load()
    switch = switches.switch_for(helper)
    # A copy of the live data brings its switches along; only the live instance asks a model.
    if not switch.enabled or outbound.is_closed():
        return Result(helper, state=OFF)
    runner = RUNNERS.get(helper)
    if runner is None:
        return Result(helper, state=NOT_BUILT)
    take = min(int(limit), int(switch.batch_size)) if limit else int(switch.batch_size)
    try:
        return runner(switch, take, dry_run, model)
    except Exception:  # one helper's failure is never the others'
        logger.exception("ai helper %s failed", helper)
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

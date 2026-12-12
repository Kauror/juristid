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

from app.ai_helpers import switches
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch

logger = logging.getLogger(__name__)

#: What «Käivita kohe» on the Haldus page may take at most: a request has 120 s.
NOW_LIMIT = 5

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

    def as_dict(self) -> dict[str, Any]:
        return {
            "helper": self.helper,
            "state": self.state,
            "considered": self.considered,
            "sent": self.sent,
            "kept": self.kept,
            "rejected": self.rejected,
            "failed": self.failed,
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


def _load() -> None:
    """Import the helpers' modules so their runners are registered."""
    import importlib

    for name in ("valdkond", "koda_said", "bill_changes", "survey_match"):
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
    if not switch.enabled:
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
    helper: str | None = None, *, limit: int | None = None, dry_run: bool = False
) -> list[Result]:
    helpers = [helper] if helper else list(Helper.values)
    return [run_one(h, limit=limit, dry_run=dry_run) for h in helpers]

"""The `worker` container: three helpers side by side (docs/adr/0284).

Run as ``python -m app.core.worker_processes``. The search refresh, the staging
sweeper and the notifications loop were a container each. They are still three
separate operating-system processes, each the same ``manage.py`` command as
before; this small parent starts them and does nothing else.

* **One that ends is started again, and the other two are not touched.** The
  pause before that grows from one second to a minute and is short again once
  the helper has stayed up for a minute.
* **One that hangs or is ended for its memory holds up nobody**: there is no
  shared loop, connection or lock between them.
* **A stop reaches all three.** SIGTERM is passed on and each finishes what it
  has in hand; Docker's own grace period is the limit, as it was.

This module never loads Django: the parent costs a few megabytes, holds no
database connection, and a setting that stops a helper from starting cannot stop
the parent from saying so. Each helper is a ``manage.py`` command, so it runs the
system checks before anything else (JOPS-004).

What the parent knows is one line per helper in ``STATE_DIR``: ``<state>
<failures in a row>``. ``check_worker`` and the host monitor read it.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("juristid.worker")


@dataclass(frozen=True)
class Helper:
    #: The loop, as `manage.py` arguments.
    run: tuple[str, ...]
    #: The question that says whether its work is being done, likewise.
    check: tuple[str, ...]


#: The names are those of the containers they used to be.
HELPERS: dict[str, Helper] = {
    "searchindex": Helper(
        run=("run_search_refresh_worker",),
        check=("check_search_freshness", "--quiet"),
    ),
    "intake-sweeper": Helper(
        run=("prune_intake_staging", "--loop"),
        check=("check_intake_staging", "--quiet"),
    ),
    "notifications": Helper(
        run=("generate_commencement_reminders", "--loop"),
        check=("generate_commencement_reminders", "--check", "--quiet"),
    ),
}

#: In the container /tmp, its own tmpfs; the host monitor reads it there.
STATE_DIR = Path(tempfile.gettempdir()) / "juristid-worker"

#: Up this long, a helper has started; the failures before that are forgotten.
SETTLED_SECONDS = 60.0
MAX_PAUSE_SECONDS = 60.0
#: This many failed starts in a row are a fault, not a restart.
FAILING_AFTER = 3


class _Child:
    def __init__(self, name: str, command: Sequence[str], state_dir: Path) -> None:
        self.name = name
        self.command = list(command)
        self.state_file = state_dir / name
        self.process: subprocess.Popen[bytes] | None = None
        self.failures = 0
        self.started = 0.0
        self.start_at = 0.0
        self.said = ""

    def say(self, state: str) -> None:
        line = f"{state} {self.failures}\n"
        if line == self.said:
            return
        # Whole or not at all: the monitor may be reading.
        fresh = self.state_file.with_name(f".{self.name}.new")
        try:
            fresh.write_text(line, encoding="ascii")
            os.replace(fresh, self.state_file)
        except OSError:
            # The helpers matter more than the note about them.
            logger.exception("worker: the state of %s could not be written", self.name)
            return
        self.said = line

    def turn(self, now: float) -> None:
        """Start it when it is due, see whether it ended, note what is known."""
        if self.process is None:
            if now < self.start_at:
                return
            try:
                self.process = subprocess.Popen(self.command)  # noqa: S603 - our own commands
            except OSError as error:
                self._failed(now, f"could not be started ({error})")
                return
            self.started = now
            self.say("starting")
            return
        code = self.process.poll()
        if code is not None:
            self.process = None
            if now - self.started >= SETTLED_SECONDS:
                self.failures = 0
            self._failed(now, f"ended with {code}")
        elif now - self.started >= SETTLED_SECONDS:
            self.failures = 0
            self.say("running")

    def _failed(self, now: float, what: str) -> None:
        self.failures += 1
        pause = min(2.0 ** (self.failures - 1), MAX_PAUSE_SECONDS)
        self.start_at = now + pause
        self.say("waiting")
        # The application's log shape, so the monitor counts it as an error line.
        logger.error("worker: %s %s; started again in %g s", self.name, what, pause)


def supervise(
    commands: Mapping[str, Sequence[str]],
    *,
    state_dir: Path = STATE_DIR,
    poll_seconds: float = 0.5,
) -> None:
    """Keep every command running until SIGTERM or SIGINT, then end them all."""
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stopping = {"now": False}

    def stop(signum: int, frame: Any) -> None:
        stopping["now"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    children = [_Child(name, command, state_dir) for name, command in commands.items()]
    while not stopping["now"]:
        for child in children:
            child.turn(time.monotonic())
        time.sleep(poll_seconds)

    running = [child.process for child in children if child.process is not None]
    for process in running:
        process.terminate()
    for process in running:
        process.wait()
    logger.info("worker: every helper has ended")


def failing(name: str, *, state_dir: Path = STATE_DIR) -> str:
    """Why the parent cannot keep this helper up, or an empty string."""
    try:
        state, count = (state_dir / name).read_text(encoding="ascii").split()
        failures = int(count)
    except (OSError, ValueError):
        return "its state is not known"
    if failures >= FAILING_AFTER:
        return f"it does not stay up ({state}, {failures} failed starts in a row)"
    return ""


def main() -> int:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    manage = str(Path(__file__).resolve().parents[2] / "manage.py")
    supervise({name: (sys.executable, manage, *helper.run) for name, helper in HELPERS.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

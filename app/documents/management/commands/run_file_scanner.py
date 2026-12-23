"""The `file-scanner` service: examine new files for viruses, in the background (ADR 0270).

    python manage.py run_file_scanner            # until stopped
    python manage.py run_file_scanner --once     # one turn, for an operator
    python manage.py run_file_scanner --check    # the healthcheck

PostgreSQL decides what waits (`app/documents/file_scan.py`): no broker, safe to
run twice, safe to kill. While the switch in Haldus is off it only looks at the
switch. A scanner that is down is a log line and another try, never an exit: the
application does not depend on this process, and nothing it does is waited for.

`--check` asks whether the loop turns, from the mark each turn leaves, and not
whether the scanner answers: that is `production_status`, where a person sees it.
"""

from __future__ import annotations

import logging
import signal
import tempfile
import time
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import DatabaseError

logger = logging.getLogger(__name__)

HEARTBEAT = Path(tempfile.gettempdir()) / "juristid-file-scanner"
#: The pause grows to this while the scanner does not answer.
MAX_PAUSE_SECONDS = 300.0


class Command(BaseCommand):
    help = "Examine files stored since the virus check was switched on (docs/adr/0270)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--once", action="store_true", help="One turn, then stop.")
        parser.add_argument("--check", action="store_true", help="Exit 1 if the loop has stopped.")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["check"]:
            self._check()
        elif options["once"]:
            self._say(self._turn())
        else:
            self._loop()

    def _check(self) -> None:
        # One turn may hold several files, each up to the scanner's own timeout.
        limit = settings.MALWARE_SCANNER_TIMEOUT_SECONDS * 2 + MAX_PAUSE_SECONDS
        try:
            age = time.time() - HEARTBEAT.stat().st_mtime
        except FileNotFoundError:
            self.stderr.write("file scanner: no mark yet")
            raise SystemExit(1) from None
        if age > limit:
            self.stderr.write(f"file scanner: last turn {int(age)} s ago (max {int(limit)} s)")
            raise SystemExit(1)

    def _turn(self) -> Any:
        from app.documents.file_scan import run_turn

        return run_turn(limit=1)

    def _say(self, turn: Any) -> None:
        if turn.examined or turn.unavailable:
            self.stdout.write(
                f"examined={turn.examined} found={turn.found} unchecked={turn.unchecked}"
                + (" scanner=unavailable" if turn.unavailable else "")
            )

    def _loop(self) -> None:
        from app.core.db_health import recycle_broken_connections

        stopping = {"now": False}

        def stop(signum: int, frame: Any) -> None:
            stopping["now"] = True

        for name in ("SIGINT", "SIGTERM"):
            signal.signal(getattr(signal, name), stop)
        interval = pause = float(settings.FILE_SCANNER_INTERVAL_SECONDS)
        self.stdout.write(f"file scanner started, every {interval:g} s")
        while not stopping["now"]:
            HEARTBEAT.touch()
            recycle_broken_connections()
            try:
                turn = self._turn()
            except (DatabaseError, OSError):
                logger.exception("file scanner turn failed")
                pause = min(pause * 2, MAX_PAUSE_SECONDS)
            else:
                self._say(turn)
                if turn.examined and not turn.unavailable:
                    # Something was waiting, so something else may be.
                    pause = interval
                    continue
                pause = min(pause * 2, MAX_PAUSE_SECONDS) if turn.unavailable else interval
            deadline = time.monotonic() + pause
            while not stopping["now"] and time.monotonic() < deadline:
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        self.stdout.write("file scanner stopped")

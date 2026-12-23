"""At most :data:`SLOTS` export downloads at once, over every web worker (ADR 0268 §10).

A download keeps one of the web server's few threads until its last byte, and somebody
who clicks all the ZIP files in a row would take most of them from everybody else.

A slot is an operating system lock on a small file. It belongs to the open file, so it
goes when the response is closed, however the download ended, and when the process that
held it dies. Nothing has to be cleaned up, and no database connection waits.

The files are in the container's own temporary folder: all the workers are in that
one container, and a lock on the export's shared folder would lean on what that
file system does with locks.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import IO

SLOTS = 3
FOLDER = Path(tempfile.gettempdir())

if sys.platform == "win32":  # Only the tests and the development server run there.
    import msvcrt

    def _lock(handle: IO[bytes]) -> None:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def take() -> IO[bytes] | None:
    """A free slot, held until it is closed. None when every one is taken."""
    for number in range(SLOTS):
        handle = (FOLDER / f"juristid-export-download-{number}.lock").open("ab")
        try:
            handle.seek(0)
            _lock(handle)
        except OSError:
            handle.close()
        else:
            return handle
    return None

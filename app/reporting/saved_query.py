"""A tile that repeats a «Küsi» answer's read (docs/adr/0281 §13), and who does the reading.

The reads belong to `app.mcp_server`, which already stands on this app, so it registers its
reader here (`app.mcp_server.apps`) instead of being imported. A tile's recipe is written and
understood by that reader alone. This module knows only what the board needs of one: its
figures now, and which periods it can take.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

#: A tile's own period that no key names: the question's span as it was asked.
AS_ASKED = "kusitud"


class Stale(Exception):
    """The saved read no longer fits what Juristid can answer."""


class Withheld(Exception):
    """The reader may not open what the saved read is about."""


@dataclass(frozen=True)
class Answer:
    """The read's table as `read_table.Table.as_dict` writes one, and the span it is for."""

    table: dict[str, Any]
    period: str
    #: The span is the tile's own and not the board's.
    own: bool


class Periods(Protocol):
    """Which periods a tile can take."""

    def chooses(self) -> bool:
        """Whether it has a period that can be changed."""

    def takes(self, key: str, today: date) -> bool:
        """Whether it can be counted for exactly this period."""

    def asked(self, today: date) -> tuple[str, str]:
        """Its question's own period: the key (or :data:`AS_ASKED`) and the label."""


class Read(Periods, Protocol):
    """One stored read, checked in full when it was opened."""

    def read(self, person: Any, chosen: str, board: str, today: date) -> Answer:
        """The table now, as ``person``. ``chosen`` is the tile's own period, "" for the board's.

        Raises :class:`Stale` or :class:`Withheld`; a read over its time limit raises the
        database's own error.
        """


_open: Callable[[Any], Read] | None = None


def register(opens: Callable[[Any], Read]) -> None:
    global _open
    _open = opens


def opened(recipe: Any) -> Read:
    """The read a tile's recipe keeps, checked now; :class:`Stale` where it no longer fits."""
    if _open is None:
        raise Stale("no reader")
    return _open(recipe)

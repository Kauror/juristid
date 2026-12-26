from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    """One document or step a source reports, in the source's own words."""

    external_id: str
    title: str
    occurred_on: dt.date | None
    url: str = ""
    detail: str = ""


def parse_day(value: object) -> dt.date | None:
    """``2026-09-07`` or ``2026-09-07T14:00:00…`` to a date; anything else to ``None``."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


class Found(list[Item]):
    """What one read gave, and what the source said about it (audit INTB-01/02).

    A list of `Item`s, so every caller that wants only the rows keeps working.
    Beside them it carries what tells a partial answer from a whole one:

    * ``reported`` — the source's own count for the query (PDR ``recordsFiltered``,
      ADR «Kokku: N», Riigikogu ``page.totalElements``); ``None`` when it gave none;
    * ``rows`` — the rows the source returned on the pages read;
    * ``unread`` — rows it returned that could not be read (no id, title or link);
    * ``undated`` — rows read whose date could not be read;
    * ``oldest`` — the oldest date among the rows returned.

    Whether a ``reported`` above ``rows`` matters is the caller's question: the
    PDR search ignores dates, so its count is every match ever.
    """

    def __init__(
        self,
        items: Iterable[Item] = (),
        *,
        reported: int | None = None,
        rows: int = 0,
        unread: int = 0,
        undated: int = 0,
        oldest: dt.date | None = None,
    ) -> None:
        super().__init__(items)
        self.reported = reported
        self.rows = rows
        self.unread = unread
        self.undated = undated
        self.oldest = oldest
        #: The page to read on from another night; ``None`` when the window was covered.
        self.next_page: int | None = None

    @property
    def short(self) -> int:
        """How many the source counted beyond the rows it returned."""
        if self.reported is None:
            return 0
        return max(0, self.reported - self.rows)

    def keep(self, wanted: Callable[[Item], bool]) -> Found:
        """The same read with only the rows ``wanted`` keeps; what the source said stays."""
        return Found(
            (item for item in self if wanted(item)),
            reported=self.reported,
            rows=self.rows,
            unread=self.unread,
            undated=self.undated,
            oldest=self.oldest,
        )

    @classmethod
    def joined(cls, parts: Iterable[list[Item]]) -> Found:
        """Several reads of one source (one per word) as one: counts add up."""
        whole = cls()
        reported: int | None = None
        for part in parts:
            whole.extend(part)
            if isinstance(part, Found):
                whole.rows += part.rows
                whole.unread += part.unread
                whole.undated += part.undated
                if part.reported is not None:
                    reported = (reported or 0) + part.reported
                if part.oldest is not None and (whole.oldest is None or part.oldest < whole.oldest):
                    whole.oldest = part.oldest
            else:
                whole.rows += len(part)
        whole.reported = reported
        return whole


def oldest_day(items: Iterable[Item]) -> dt.date | None:
    days = [item.occurred_on for item in items if item.occurred_on is not None]
    return min(days) if days else None


def reported_count(value: object) -> int | None:
    """A source's own count, when it is a whole number (``True`` is not one)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value

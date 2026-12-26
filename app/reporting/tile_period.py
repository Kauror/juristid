"""A tile's own period: which it may have, and what the tile's menu offers (docs/adr/0281 §14).

Only a tile made from a «Küsi» answer has the choice. One that is a block of Statistika takes
every period its page does; one that repeats a read takes those the read can be made for
exactly, and only those are offered.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from app.reporting import board_blocks as blocks
from app.reporting import context as ctx
from app.reporting import saved_query
from app.reporting.metric_catalogue import CATALOGUE
from app.reporting.models import BoardTile, BoardTileKind
from app.reporting.opinion_stats import FIRST_YEAR
from app.reporting.saved_query import AS_ASKED
from app.reporting.selectors.sent_opinions import period_params

PARAM_YEAR = "aasta"


class _BlockPeriods:
    """The periods of a saved answer that is a block of Statistika: every one its page takes."""

    def __init__(self, tile: BoardTile, person: Any) -> None:
        self._tile, self._person = tile, person
        self._block = blocks.BLOCKS.get(tile.key)

    def chooses(self) -> bool:
        block = self._block
        if block is None or block.is_own:
            return False
        if block.is_opinion:
            return block.kind != blocks.TREND_PANEL  # a trend is drawn over all its years
        return CATALOGUE[block.key].respects_period

    def takes(self, key: str, today: date) -> bool:
        if ctx.parse_period(key, today).key != key:
            return False
        if self._block is None or not self._block.is_opinion:
            return self._block is not None
        context = ctx.from_params(self._person, {ctx.PARAM_PERIOD: key}, today=today)
        return period_params(context) is not None

    def asked(self, today: date) -> tuple[str, str]:
        return self._tile.period, ctx.parse_period(self._tile.period, today).label


def of(tile: BoardTile, person: Any) -> saved_query.Periods | None:
    """The tile's periods, or None where it has none to choose. A read is checked once, here."""
    if not tile.source:
        return None
    periods: saved_query.Periods
    if tile.kind == BoardTileKind.QUERY:
        try:
            periods = saved_query.opened(tile.recipe)
        except saved_query.Stale:
            return None
    else:
        periods = _BlockPeriods(tile, person)
    return periods if periods.chooses() else None


def chosen(params: Mapping[str, str], today: date) -> str | None:
    """The key a press of the tile's menu names: "" for the board's; None if unreadable."""
    raw = params.get(ctx.PARAM_PERIOD, "").strip()
    if raw in ("", AS_ASKED):
        return raw
    if raw == PARAM_YEAR:
        raw = params.get(PARAM_YEAR, "").strip()
        if not raw.isdigit():
            return None
    period = ctx.readable_period({**params, ctx.PARAM_PERIOD: raw}, today)
    return None if period is None else period.key


def menu(tile: BoardTile, person: Any, today: date) -> dict[str, Any] | None:
    """What the tile's menu draws, or None where the tile has no period to choose."""
    periods = of(tile, person)
    if periods is None:
        return None
    quick = [
        {"key": option.key, "label": option.label}
        for option in ctx.period_options(today)
        if periods.takes(option.key, today)
    ]
    years = [
        str(year)
        for year in range(today.year, FIRST_YEAR - 1, -1)
        if periods.takes(str(year), today)
    ]
    key, label = periods.asked(today)
    if key and key not in {option["key"] for option in quick} | set(years):
        # The question's own span, when none of the choices is it.
        quick.insert(0, {"key": key, "label": label})
    period = ctx.parse_period(tile.period, today)
    return {
        "label": (label if tile.period == key else period.label) if tile.period else "",
        "quick": quick,
        "years": years,
        "year": tile.period if tile.period in years else "",
        "days": periods.takes(ctx.day_period(today, today).key, today),
        "chosen": period if period.is_day_range and period.key == tile.period else None,
        "first_day": f"{FIRST_YEAR}-01-01",
        "last_day": today.isoformat(),
    }

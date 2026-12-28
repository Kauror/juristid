"""A tile's own period: which it may have, and what the tile's menu offers (docs/adr/0281 §14, §19).

A tile made from a «Küsi» answer has the choice, and so does a single number that is counted
over a period; one that says how things stand now has none. A block of Statistika takes every
period its page does; a tile that repeats a read takes those the read can be made for exactly,
and only those are offered.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from app.matters import my_statistics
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
    """The periods of a block of Statistika or an own figure: every one its page takes."""

    def __init__(self, tile: BoardTile, person: Any) -> None:
        self._tile, self._person = tile, person
        self._block = blocks.BLOCKS.get(tile.key)

    def chooses(self) -> bool:
        block = self._block
        if block is None:
            return False
        if block.is_own:
            figure = my_statistics.FIGURES[block.key.removeprefix(blocks.OWN_PREFIX)]
            return figure.mode != my_statistics.PRESENT
        if block.is_opinion:
            return block.kind != blocks.TREND_PANEL  # a trend is drawn over all its years
        return CATALOGUE[block.key].respects_period

    def takes(self, key: str, today: date) -> bool:
        if ctx.parse_period(key, today).key != key:
            return False
        if self._block is None:
            return False
        if not (self._block.is_opinion or self._block.is_number):
            return True
        context = ctx.from_params(self._person, {ctx.PARAM_PERIOD: key}, today=today)
        return period_params(context) is not None

    def asked(self, today: date) -> tuple[str, str]:
        return self._tile.period, ctx.parse_period(self._tile.period, today).label


def _is_number(tile: BoardTile) -> bool:
    block = blocks.BLOCKS.get(tile.key) if tile.kind != BoardTileKind.QUERY else None
    return block is not None and block.is_number


def _quick(tile: BoardTile, today: date) -> list[ctx.Period]:
    """The bar's choices; a number has the last week before them."""
    week = [ctx.last_week(today)] if _is_number(tile) else []
    return [*week, *ctx.period_options(today)]


def of(tile: BoardTile, person: Any) -> saved_query.Periods | None:
    """The tile's periods, or None where it has none to choose. A read is checked once, here."""
    if not tile.source and not _is_number(tile):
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
        for option in _quick(tile, today)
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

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


def chooses(tile: BoardTile) -> bool:
    if not tile.source:
        return False
    if tile.kind == BoardTileKind.QUERY:
        return saved_query.reader().chooses(tile.recipe)
    block = blocks.BLOCKS.get(tile.key)
    if block is None or block.is_own:
        return False
    if block.is_opinion:
        return block.kind != blocks.TREND_PANEL  # a trend is drawn over all its years
    return CATALOGUE[block.key].respects_period


def takes(tile: BoardTile, person: Any, key: str, today: date) -> bool:
    """Whether the tile can show exactly the period ``key`` names."""
    if tile.kind == BoardTileKind.QUERY:
        return saved_query.reader().takes(tile.recipe, key, today)
    if ctx.parse_period(key, today).key != key:
        return False
    if not blocks.BLOCKS[tile.key].is_opinion:
        return True
    return period_params(ctx.from_params(person, {ctx.PARAM_PERIOD: key}, today=today)) is not None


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
    try:
        if not chooses(tile):
            return None
        quick = [
            {"key": option.key, "label": option.label}
            for option in ctx.period_options(today)
            if takes(tile, person, option.key, today)
        ]
        years = [
            str(year)
            for year in range(today.year, FIRST_YEAR - 1, -1)
            if takes(tile, person, str(year), today)
        ]
        named = {option["key"] for option in quick} | set(years)
        if tile.kind == BoardTileKind.QUERY:
            key, label = saved_query.reader().asked(tile.recipe, today)
        else:
            key, label = tile.period, ctx.parse_period(tile.period, today).label
        if key and key not in named:
            # The question's own span, when none of the choices is it.
            quick.insert(0, {"key": key, "label": label})
        days = takes(tile, person, ctx.day_period(today, today).key, today)
    except saved_query.Stale:
        return None
    period = ctx.parse_period(tile.period, today)
    return {
        "quick": quick,
        "years": years,
        "year": tile.period if tile.period in years else "",
        "days": days,
        "chosen": period if period.is_day_range and period.key == tile.period else None,
        "first_day": f"{FIRST_YEAR}-01-01",
        "last_day": today.isoformat(),
    }

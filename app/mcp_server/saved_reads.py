"""A «Küsi» table kept as a question and asked again (docs/adr/0281 §13).

`draft` turns one table of an answer into what a tile on «Minu statistika töölaud» keeps: the
block of Statistika it is, or else the read behind it (the tool, its arguments, where the rows
are, the columns and the chart). `SavedRead` runs such a read for whoever opens the board,
through the tool's own argument model, reader and labelling, so a tile can never show more than
the tool would tell that person now. No model is asked and nothing is written.

Only the reads that count are here. A list of records (Teemad, opinions, activity) is not a
figure; a table that points at a row by its number is refused, since the row there tomorrow may
be another one.

**The period.** Each tool says its span in its own arguments. `_fitted` writes a period of
Statistika (`reporting.context.Period`) into them, or answers ``None`` where the tool cannot
take exactly that span; the nearest one is never used in its place.
"""

from __future__ import annotations

import functools
import importlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from django.db import OperationalError

from app.core.dates import format_estonian_date
from app.reporting import board_blocks as blocks
from app.reporting import context as ctx
from app.reporting import read_table
from app.reporting.metric_catalogue import CATALOGUE
from app.reporting.metric_types import TimeBasis
from app.reporting.models import BoardTileKind
from app.reporting.opinion_stats import FIRST_YEAR, TREND_TITLES
from app.reporting.saved_query import AS_ASKED, Answer, Stale, Withheld

METRIC = "get_metric"
OPINIONS = "get_opinion_statistics"
QUERY = "query_data"
#: «Küsi»'s own read of the two «arvestamine» blocks; its tables are always those blocks.
OUTCOMES = "get_opinion_outcomes"
TOOLS = (METRIC, OPINIONS, QUERY)

NOW = "Hetkeseis"
ALL = "Kõik aastad"

#: Where the counts stand in each answer. Anything else in it is a list or a note.
_OPINION_PATHS = frozenset(
    {
        "figures",
        "by_lawyer",
        "by_month",
        "by_act_type",
        "by_valdkond",
        "by_sender",
        "by_addressee",
    }
)
_METRIC_PATHS = frozenset(
    {"", "segments", "distribution", "comparison", "coverage", "matrix.rows", "matrix"}
)
#: What a table of a metric shows, by how its block on the page is drawn.
_BLOCK_PATHS = {
    blocks.CARD: ("",),
    blocks.COMPARISON: ("comparison",),
    blocks.TREND: ("segments",),
    blocks.COMPOSITION: ("segments", "distribution"),
    blocks.MATRIX: ("matrix.rows",),
}
_METRIC_FILTERS = {
    "record_mode": ctx.PARAM_RECORD_MODE,
    "origin": ctx.PARAM_ORIGIN,
    "track": ctx.PARAM_TRACK,
    "stage": ctx.PARAM_STAGE,
    "valdkond": ctx.PARAM_POLICY_AREA,
}
_METRIC_PERIODS = {
    ctx.PERIOD_CURRENT: "current",
    ctx.PERIOD_PREVIOUS: "previous",
    ctx.PERIOD_LAST_FIVE: "last5",
    ctx.PERIOD_ALL: "all",
}
_ROLLING = {"3m": ctx.PERIOD_THREE_MONTHS, "6m": ctx.PERIOD_SIX_MONTHS}
_ROLLING |= {"12m": ctx.PERIOD_TWELVE_MONTHS}

#: The day a record of the entity counts on when the question names none. Teemad have several
#: (received, closed, the number's year), so a count of them without one is a count of now.
_ENTITY_DAY = {
    "opinions": "sent",
    "engagements": "occurred",
    "important_dates": "date",
    "register_findings": "date",
    "draft_candidates": "listed",
}
#: Whole numbers of the catalogue that are years.
_YEAR_FIELDS = frozenset({"year", "reporting_year", "matter_year"})
_SPAN_OPERATORS = frozenset({"eq", "in", "gt", "gte", "lt", "lte"})

_YEAR = r"(?:19|20)\d{2}"
_YEAR_IN_TEXT = re.compile(
    rf"[\s,(–-]*\b{_YEAR}(?:\s?[–-]\s?{_YEAR})?\b(?:\.?\s*(?:aastal|aasta|a\.))?\)?"
)
_ANY_YEAR = re.compile(rf"(?<!\d){_YEAR}(?!\d)")


@dataclass(frozen=True)
class Draft:
    """What the board is asked to keep for one table."""

    kind: str
    key: str
    recipe: dict[str, Any]
    title: str
    #: The tile's own period; "" follows the board.
    period: str
    width: int = 1


@dataclass(frozen=True)
class _Asked:
    """The span a question was asked for."""

    key: str
    #: Said for :data:`AS_ASKED` and for a read without a period; else the key's own label.
    label: str = ""
    #: The span can be changed to another.
    chooses: bool = True


@dataclass
class _Span:
    first: date | None = None
    last: date | None = None
    texts: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# A table of an answer, as a tile
# ---------------------------------------------------------------------------


def draft(
    table: Mapping[str, Any], step: Mapping[str, Any], asked_on: date, today: date
) -> Draft | None:
    """The tile for one table of an answer, or None where it cannot be repeated as a count."""
    try:
        return _draft(table, step, asked_on, today)
    except Stale:
        return None  # an old answer, kept in a form today's reads do not take


def _draft(
    table: Mapping[str, Any], step: Mapping[str, Any], asked_on: date, today: date
) -> Draft | None:
    # Stored JSON, written by the code of its day: every shape is checked before it is used.
    if not isinstance(table, Mapping) or not isinstance(step, Mapping):
        raise Stale("shape")
    tool, path = str(step.get("tool") or ""), str(table.get("path") or "")
    arguments = step.get("arguments")
    if step.get("outcome") != "ok" or not isinstance(arguments, Mapping):
        return None
    arguments = {str(key): value for key, value in arguments.items() if value is not None}
    if tool == OUTCOMES:
        return _outcomes(table, path, arguments, asked_on, today)
    if tool not in TOOLS:
        return None
    arguments.pop("with_opinions", None)  # a list beside the counts, never drawn on a tile
    arguments = _validated(tool, arguments)
    asked = _asked(tool, arguments, asked_on)
    if asked is None:
        return None
    if tool == OPINIONS and path.startswith("trends."):
        return _trend(table, path, arguments, step.get("result"))
    if tool == METRIC and (block := _metric_block(table, path, arguments, asked, asked_on, today)):
        return block
    keys = _texts(table, "keys")
    if not keys or len(keys) != len(_texts(table, "headers")):
        raise Stale("columns")
    if not _counts(tool, path, keys):
        return None
    if asked.key and asked.key != AS_ASKED:
        asked = _Asked(_kept_key(asked.key, asked_on, today), asked.label, asked.chooses)
    title = _without_year(str(table.get("title") or "")) or "Tabel"
    headers = [_without_year(str(h)) or str(h) for h in _texts(table, "headers")]
    if asked.chooses and any(_ANY_YEAR.search(text) for text in (title, *headers)):
        # A name in the table still says a year, so the figures must stay that year's.
        asked = _Asked(_fixed_key(asked.key, asked_on), asked.label, False)
    if asked.key not in ("", AS_ASKED):
        # A span the tool took and Statistika's periods do not name is not kept as another.
        if _fitted(tool, arguments, _named(asked.key, today), today) is None:
            raise Stale("period")
    title = title[:120]
    read = {
        "tool": tool,
        "arguments": arguments,
        "path": path,
        "keys": keys,
        "headers": headers,
        "chart": str(table.get("chart") or "none"),
        "chart_x": str(table.get("chart_x") or ""),
        "chart_y": _texts(table, "chart_y"),
        "period": asked.key,
        "label": asked.label,
        "chooses": asked.chooses,
    }
    return Draft(
        kind=BoardTileKind.QUERY,
        key=tool,
        # Texts only, as every tile's filters are: the release before this one looks tiles up
        # by their filters, and a list among them would break its pages after going back.
        recipe={"title": title, "read": json.dumps(read, ensure_ascii=False, sort_keys=True)},
        title=title,
        period=asked.key,
        width=2 if len(keys) > 3 else 1,
    )


def _texts(table: Mapping[str, Any], name: str) -> list[str]:
    found = table.get(name) or []
    if not isinstance(found, list):
        raise Stale(name)
    return [str(each) for each in found]


def _outcomes(
    table: Mapping[str, Any], path: str, arguments: dict[str, Any], asked_on: date, today: date
) -> Draft | None:
    key = {"opinions_and_teemad": blocks.SUCCESS_KEY, "proposals": blocks.PROPOSALS_KEY}.get(
        path.partition(".")[0]
    )
    if key is None or not set(arguments) <= {"period", "year", "from", "to"}:
        return None  # narrowed to anything, such as one lawyer: never kept (ADR 0264)
    # The same four arguments, read by the same rules, as `get_opinion_statistics` has.
    asked = _opinions_asked(_validated(OPINIONS, arguments), asked_on)
    return None if asked is None else _block(key, {}, table, asked, asked_on, today)


def _trend(
    table: Mapping[str, Any], path: str, arguments: dict[str, Any], result: Any
) -> Draft | None:
    """A long-term trend is a block of Ülevaade, over all its years whatever the period."""
    if not path.endswith(".years") or arguments.get("lawyer") or arguments.get("valdkond"):
        return None
    found = read_table.resolve(result, path.removesuffix(".years"))
    trend = str(found.get("trend") or "") if isinstance(found, dict) else ""
    if trend not in TREND_TITLES:
        return None
    key = f"{blocks.ULEVAADE_PREFIX}trend-{trend}"
    return Draft(BoardTileKind.BLOCK, key, {}, _title(table, key), "")


def _metric_block(
    table: Mapping[str, Any],
    path: str,
    arguments: dict[str, Any],
    asked: _Asked,
    asked_on: date,
    today: date,
) -> Draft | None:
    """The metric's own block, where it is drawn on Statistika and shows what the table did."""
    block = blocks.BLOCKS.get(str(arguments.get("metric") or ""))
    if block is None or path not in _BLOCK_PATHS.get(block.kind, ()):
        return None
    filters = {_METRIC_FILTERS[k]: str(v) for k, v in arguments.items() if k in _METRIC_FILTERS}
    return _block(block.key, filters, table, asked, asked_on, today)


def _block(
    key: str,
    filters: dict[str, str],
    table: Mapping[str, Any],
    asked: _Asked,
    asked_on: date,
    today: date,
) -> Draft | None:
    block = blocks.BLOCKS[key]
    try:
        recipe = blocks.recipe(block, filters)
    except blocks.UnknownBlock:
        return None
    period = _kept_key(asked.key, asked_on, today) if asked.chooses else ""
    if period:
        _named(period, today)
    return Draft(BoardTileKind.BLOCK, key, recipe, _title(table, key), period, block.width)


def _title(table: Mapping[str, Any], key: str) -> str:
    """The table's name for a block; "" (the block's own) where it would keep a year."""
    title = _without_year(str(table.get("title") or ""))
    if _ANY_YEAR.search(title) or title == blocks.BLOCKS[key].label:
        return ""
    return title[:120]


def _counts(tool: str, path: str, keys: list[str]) -> bool:
    if any(part.isdigit() for name in (path, *keys) for part in name.split(".")):
        return False
    if tool == OPINIONS:
        return path in _OPINION_PATHS
    if tool == METRIC:
        return path in _METRIC_PATHS
    return path == "rows" or (path == "" and keys == ["matching_records"])


def _without_year(text: str) -> str:
    """«Arvamused 2026. aastal kuude kaupa» → «Arvamused kuude kaupa»; two years are left."""
    if len(_YEAR_IN_TEXT.findall(text)) != 1:
        return text.strip()
    rest = " ".join(_YEAR_IN_TEXT.sub("", text).split()).strip(" ,:–-")
    return rest[:1].upper() + rest[1:]


# ---------------------------------------------------------------------------
# The span of a question
# ---------------------------------------------------------------------------


def _asked(tool: str, arguments: Mapping[str, Any], asked_on: date) -> _Asked | None:
    if tool == METRIC:
        return _metric_asked(arguments)
    if tool == OPINIONS:
        return _opinions_asked(arguments, asked_on)
    return _query_asked(arguments, asked_on)


def _metric_asked(arguments: Mapping[str, Any]) -> _Asked | None:
    definition = CATALOGUE.get(str(arguments.get("metric") or ""))
    if definition is None:
        return None
    if not definition.respects_period:
        now = definition.time_basis == TimeBasis.POINT_IN_TIME
        return _Asked("", NOW if now else ALL, chooses=False)
    raw = str(arguments.get("period") or "current")
    names = {name: key for key, name in _METRIC_PERIODS.items()}
    return _Asked(names.get(raw, raw))


def _opinions_asked(arguments: Mapping[str, Any], asked_on: date) -> _Asked | None:
    if bool(arguments.get("from")) != bool(arguments.get("to")):
        return None
    if arguments.get("from"):
        try:
            first = date.fromisoformat(str(arguments["from"]))
            last = date.fromisoformat(str(arguments["to"]))
        except ValueError:
            return None
        if first == date(FIRST_YEAR, 1, 1) and last == asked_on:
            return _Asked(ctx.PERIOD_ALL)
        return _Asked(_key(first, last, asked_on))
    if arguments.get("year"):
        return _Asked(str(arguments["year"]))
    return _Asked(_ROLLING[str(arguments.get("period") or "12m")])


def _key(first: date, last: date, asked_on: date) -> str:
    """The name of a span of days, as it reads on the day it was asked for."""
    year = asked_on.year
    whole = (first.month, first.day) == (1, 1)
    if whole and last in (asked_on, date(year, 12, 31)):
        if first.year == year:
            return str(year)
        if first.year == year - 4:
            return ctx.PERIOD_LAST_FIVE
    if whole and (last.month, last.day) == (12, 31) and first.year <= last.year:
        return str(first.year) if first.year == last.year else f"{first.year}-{last.year}"
    twelve = ctx.twelve_months(asked_on)
    if (first, last) == (twelve.first_day, twelve.last_day):
        return ctx.PERIOD_TWELVE_MONTHS
    return ctx.day_period(first, last).key


def _kept_key(key: str, asked_on: date, today: date) -> str:
    """The period a tile starts on: this year moves with the calendar, a past one does not.

    «Eelmine aasta» is kept as that year. An answer saved only in a later year keeps the
    years it was about: it must not change on the way to the board.
    """
    if key == ctx.PERIOD_PREVIOUS or asked_on.year != today.year:
        return _fixed_key(key, asked_on)
    return ctx.PERIOD_CURRENT if key == str(asked_on.year) else key


def _named(key: str, today: date) -> ctx.Period:
    """The period ``key`` names; :class:`Stale` where Statistika would read another in its place."""
    period = ctx.parse_period(key, today)
    if period.key != key:
        raise Stale("period")
    return period


def _fixed_key(key: str, asked_on: date) -> str:
    """The same span without a name that moves with the calendar."""
    if key in ("", AS_ASKED, ctx.PERIOD_ALL):
        return key
    period = _named(key, asked_on)
    if period.first_day is not None and period.last_day is not None:
        return ctx.day_period(period.first_day, period.last_day).key
    if period.start_year == period.end_year:
        return str(period.start_year)
    return f"{period.start_year}-{period.end_year}"


def _query_asked(arguments: Mapping[str, Any], asked_on: date) -> _Asked | None:
    if arguments.get("include_test_data"):
        return None
    clocks = _clocks(arguments)
    if clocks is None:
        return None
    filtered = _filtered(arguments, clocks)
    if len(filtered) > 1:
        return None  # two spans at once: no one period says what is counted
    if not filtered:
        if _clock(arguments, clocks) is not None:
            return _Asked(ctx.PERIOD_ALL)
        grouped = any(name in clocks for name in _groups(arguments))
        return _Asked("", ALL if grouped else NOW, chooses=False)
    name = filtered[0]
    span = _days(arguments, name, clocks[name])
    if span is None:
        return None
    if span.first and span.last:
        return _Asked(_key(span.first, span.last, asked_on))
    this_year = span.first == date(asked_on.year, 1, 1)
    if this_year and clocks[name] and name != "date":
        return _Asked(str(asked_on.year))  # nothing is received or sent after today
    return _Asked(AS_ASKED, _open_label(span, clocks[name]))


def _open_label(span: _Span, days: bool) -> str:
    end = span.first or span.last
    if end is None:
        return ""
    return f"{'Alates' if span.first else 'Kuni'} {format_estonian_date(end) if days else end.year}"


def _clocks(arguments: Mapping[str, Any]) -> dict[str, bool] | None:
    """The entity's fields a period can be read against; True for days, False for years."""
    from app.mcp_server.query_data import catalogue

    entity = catalogue().get(str(arguments.get("entity") or ""))
    if entity is None:
        return None
    return {
        f.name: f.kind == "date"
        for f in entity.fields
        if f.kind == "date" or f.name in _YEAR_FIELDS
    }


def _groups(arguments: Mapping[str, Any]) -> list[str]:
    return [str(name).partition(":")[0] for name in arguments.get("group_by") or []]


def _spans(arguments: Mapping[str, Any], clocks: Mapping[str, bool]) -> list[dict[str, Any]]:
    return [
        f
        for f in arguments.get("filters") or []
        if f.get("field") in clocks and f.get("op") in _SPAN_OPERATORS
    ]


def _filtered(arguments: Mapping[str, Any], clocks: Mapping[str, bool]) -> list[str]:
    return sorted({str(f["field"]) for f in _spans(arguments, clocks)})


def _clock(arguments: Mapping[str, Any], clocks: Mapping[str, bool]) -> str | None:
    """The one field the question's period is read against, or None."""
    filtered = _filtered(arguments, clocks)
    if filtered:
        return filtered[0] if len(filtered) == 1 else None
    grouped = sorted({name for name in _groups(arguments) if name in clocks})
    if grouped:
        return grouped[0] if len(grouped) == 1 else None
    return _ENTITY_DAY.get(str(arguments.get("entity")))


def _days(arguments: Mapping[str, Any], name: str, days: bool) -> _Span | None:
    """The span the filters on ``name`` leave, both ends included."""
    span = _Span()
    for each in _spans(arguments, {name: days}):
        op, value = each["op"], each.get("value")
        try:
            if op == "in":
                years = sorted({int(year) for year in value or []})
                if not years or years[-1] - years[0] != len(years) - 1:
                    return None  # years with a gap between them are not one period
                first, last = date(years[0], 1, 1), date(years[-1], 12, 31)
            elif days:
                first = last = date.fromisoformat(str(value))
            else:
                year = int(str(value))
                first, last = date(year, 1, 1), date(year, 12, 31)
            day = timedelta(days=1)
            lower = {"eq": first, "in": first, "gte": first, "gt": last + day}.get(op)
            upper = {"eq": last, "in": last, "lte": last, "lt": first - day}.get(op)
        except (TypeError, ValueError, OverflowError):
            return None  # not a day or a year, or the calendar's own first or last one
        if lower is not None:
            span.first = max(span.first, lower) if span.first else lower
        if upper is not None:
            span.last = min(span.last, upper) if span.last else upper
    if span.first and span.last and span.first > span.last:
        return None
    return span


# ---------------------------------------------------------------------------
# A period, in a tool's own arguments
# ---------------------------------------------------------------------------


def _fitted(
    tool: str, arguments: Mapping[str, Any], period: ctx.Period, today: date
) -> dict[str, Any] | None:
    """The arguments for exactly ``period``, or None where the tool cannot take it."""
    if tool == METRIC:
        if period.is_day_range:
            return None
        return {**arguments, "period": _METRIC_PERIODS.get(period.key, period.key)}
    if tool == OPINIONS:
        return _fitted_opinions(arguments, period, today)
    return _fitted_query(arguments, period)


def _fitted_opinions(
    arguments: Mapping[str, Any], period: ctx.Period, today: date
) -> dict[str, Any] | None:
    kept = {k: v for k, v in arguments.items() if k not in ("period", "year", "from", "to")}
    rolling = {key: name for name, key in _ROLLING.items()}.get(period.key)
    if rolling:
        return {**kept, "period": rolling}
    first = period.start_date or date(FIRST_YEAR, 1, 1)
    last = min(period.end_date or today, today)
    if first.year < FIRST_YEAR or first > last:
        return None
    if not period.is_day_range and period.start_year and period.start_year == period.end_year:
        return {**kept, "year": period.start_year}
    return {**kept, "from": first.isoformat(), "to": last.isoformat()}


def _fitted_query(arguments: Mapping[str, Any], period: ctx.Period) -> dict[str, Any] | None:
    from app.mcp_server.query_data import MAX_FILTERS

    clocks = _clocks(arguments)
    name = _clock(arguments, clocks) if clocks else None
    if not clocks or name is None:
        return None
    mine = _spans(arguments, {name: clocks[name]})
    kept = [f for f in arguments.get("filters") or [] if f not in mine]
    if not period.is_all:
        ends: tuple[Any, Any]
        if clocks[name]:
            ends = (str(period.start_date), str(period.end_date))
        elif period.is_day_range:
            return None  # a year in a Teema's number cannot be cut at a day
        else:
            ends = (period.start_year, period.end_year)
        kept += [
            {"field": name, "op": op, "value": value}
            for op, value in zip(("gte", "lte"), ends, strict=True)
        ]
    if len(kept) > MAX_FILTERS:
        return None
    return {**arguments, "filters": kept}


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


@functools.cache
def _spec(tool: str) -> Any:
    from app.mcp_server.server import tool_specs

    if tool not in TOOLS:
        raise Stale(tool)
    return next(spec for spec in tool_specs() if spec.name == tool)


def _validated(tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments as the tool's own model reads them, without the ones not given."""
    from pydantic import ValidationError

    try:
        read = _spec(tool).arguments.model_validate(dict(arguments))
    except ValidationError as error:
        raise Stale("arguments") from error
    dumped = read.model_dump(mode="json", by_alias=True, exclude_unset=True)
    return {key: value for key, value in dumped.items() if value is not None}


def _slow(error: BaseException | None) -> OperationalError | None:
    """The database's own error behind a refusal, so a slow read is not called an outdated one."""
    while error is not None:
        if isinstance(error, OperationalError):
            return error
        error = error.__cause__
    return None


def _wants_all(arguments: Mapping[str, Any]) -> bool:
    """No limit was asked for, or only a ceiling: a longer period then has more rows to show.

    A small limit is part of the question («viis suurimat») and stays.
    """
    from app.mcp_server.query_data import DEFAULT_GROUPS

    return int(arguments.get("limit", DEFAULT_GROUPS)) >= DEFAULT_GROUPS


def _run(person: Any, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    from app.mcp_server.server import READERS_MODULE, read_labelled

    spec = _spec(tool)
    given = spec.arguments.model_validate(_validated(tool, arguments)).model_dump_one_level()
    if tool == QUERY and _wants_all(arguments):
        given["every_group"] = True
    readers = importlib.import_module(READERS_MODULE)
    try:
        answer = read_labelled(spec, readers, person, given)
    except readers.NotFound as error:
        raise Withheld(tool) from error
    except readers.ReaderError as error:
        if slow := _slow(error):
            raise slow from slow.__cause__  # not from the refusal, which hides it
        raise Stale(tool) from error
    # As the answer was kept: dates and decimals as text, so the columns read the same.
    return dict(json.loads(json.dumps(spec.project(dict(answer)), default=str)))


class SavedRead:
    """`app.reporting.saved_query.Read`, over the tools that count."""

    def __init__(self, stored: Any) -> None:
        self._recipe = _recipe(stored)

    def read(self, person: Any, chosen: str, board: str, today: date) -> Answer:
        recipe = self._recipe
        arguments, label, own = self._period(chosen, board, today)
        result = _run(person, recipe["tool"], arguments)
        spec = {
            "call": 1,
            "title": recipe["title"],
            "path": recipe["path"],
            "columns": [
                {"key": key, "label": label}
                for key, label in zip(recipe["keys"], recipe["headers"], strict=True)
            ],
            **{name: recipe[name] for name in ("chart", "chart_x", "chart_y")},
        }
        if _nothing_at(result, recipe["path"]):
            return Answer({"rows": []}, label, own)
        step = {"tool": recipe["tool"], "outcome": "ok", "result": result}
        table, _why = read_table.build_table(spec, [step])
        if table is None:
            raise Stale("table")
        return Answer(table.as_dict(), label, own)

    def _period(self, chosen: str, board: str, today: date) -> tuple[dict[str, Any], str, bool]:
        """The arguments to run, the span's name, and whether it is the tile's own."""
        recipe = self._recipe
        tool, arguments = recipe["tool"], recipe["arguments"]
        if not recipe["chooses"] and not recipe["period"]:
            return arguments, recipe["label"], False
        wanted = [(chosen, True)] if chosen else [(board, False)]
        for key, own in (*(wanted if recipe["chooses"] else ()), (recipe["period"], True)):
            if key == AS_ASKED:
                return arguments, recipe["label"], True
            period = ctx.parse_period(key, today)
            fitted = _fitted(tool, arguments, period, today) if period.key == key else None
            if fitted is not None:
                return fitted, _period_label(tool, arguments, period), own
        raise Stale("period")

    def chooses(self) -> bool:
        return bool(self._recipe["chooses"])

    def takes(self, key: str, today: date) -> bool:
        recipe = self._recipe
        if not recipe["chooses"]:
            return False
        if key == AS_ASKED:
            return bool(recipe["period"] == AS_ASKED)
        period = ctx.parse_period(key, today)
        if period.key != key:
            return False
        return _fitted(recipe["tool"], recipe["arguments"], period, today) is not None

    def asked(self, today: date) -> tuple[str, str]:
        recipe = self._recipe
        if recipe["period"] in ("", AS_ASKED):
            return recipe["period"], recipe["label"]
        return recipe["period"], ctx.parse_period(recipe["period"], today).label


def _period_label(tool: str, arguments: Mapping[str, Any], period: ctx.Period) -> str:
    if tool == METRIC:
        definition = CATALOGUE.get(str(arguments.get("metric") or ""))
        if definition is not None and definition.time_basis == TimeBasis.REPORTING_YEAR:
            return period.register_label
    return period.label


def _nothing_at(result: Any, path: str) -> bool:
    """The answer says null where the table would be: nothing to show for this period."""
    parts = path.split(".") if path else []
    return any(
        read_table.resolve(result, ".".join(parts[:end])) is None
        for end in range(1, len(parts) + 1)
    )


_READ_TYPES: dict[str, type] = {
    "tool": str,
    "arguments": dict,
    "path": str,
    "keys": list,
    "headers": list,
    "chart": str,
    "chart_x": str,
    "chart_y": list,
    "period": str,
    "label": str,
    "chooses": bool,
}


def _recipe(raw: Any) -> dict[str, Any]:
    """A stored recipe, checked in full before every read: the row outlives the code."""
    if not isinstance(raw, Mapping) or set(raw) != {"title", "read"}:
        raise Stale("recipe")
    try:
        recipe = json.loads(raw["read"])
    except (TypeError, ValueError) as error:
        raise Stale("recipe") from error
    if not isinstance(recipe, dict) or set(recipe) != set(_READ_TYPES):
        raise Stale("recipe")
    if any(not isinstance(recipe[name], kind) for name, kind in _READ_TYPES.items()):
        raise Stale("recipe")
    recipe["title"] = str(raw["title"])
    if len(recipe["keys"]) != len(recipe["headers"]) or recipe["tool"] not in TOOLS:
        raise Stale("recipe")
    if not _counts(recipe["tool"], recipe["path"], [str(key) for key in recipe["keys"]]):
        raise Stale("recipe")
    recipe["arguments"] = _validated(recipe["tool"], recipe["arguments"])
    if recipe["tool"] == QUERY and recipe["arguments"].get("include_test_data"):
        raise Stale("recipe")
    return recipe

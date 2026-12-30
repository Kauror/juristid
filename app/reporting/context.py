"""The filter state, parsed from the URL once and passed down.

Every Statistika surface is a pure function of this object. Nothing reads
``request.GET`` below this module, which is what makes the filters survive a
refresh, a Back button and a pasted link without three views agreeing to
remember the same thing.

Two decisions worth stating.

**The viewer, not the user.** ``ReportingContext.viewer`` is whatever
``core.decorators.viewer_for`` returned — a signed-in person, or the department
sentinel when the shared gate has been passed and no persona chosen. It is the
only thing the selectors authorize against, and it is never ``request.user``
directly, because with no persona selected that is anonymous and would render
an empty department (Stage-2D auth brief 6).

**Period is not one column.** ``Period`` carries a span of years and nothing
else. Which *field* that span is compared against is a property of the metric,
not of the filter, and is resolved by the metric's ``TimeBasis``. A single
"date" filter that quietly chose a column would give four different answers to
the same question depending on which page you asked it from (brief 14).
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any, TypeVar, cast

from django.http import HttpRequest
from django.utils import timezone

from app.core.dates import format_estonian_date, parse_flexible_date
from app.core.decorators import viewer_for
from app.workflow.dates import EARLIEST_DAY, LATEST_DAY, year_from

T = TypeVar("T")

#: URL parameter names. Estonian and ASCII: a filter people paste into chat
#: must not depend on how their client encodes ``ä``.
PARAM_PERIOD = "periood"
PARAM_RECORD_MODE = "liik"
PARAM_ORIGIN = "paritolu"
PARAM_OWNER = "vastutaja"
PARAM_POLICY_AREA = "valdkond"
PARAM_STAGE = "hetkeseis"
PARAM_TRACK = "menetlusliik"
PARAM_TAG = "silt"
PARAM_SECTION = "sektsioon"
PARAM_FILE_TYPE = "failityyp"

PERIOD_CURRENT = "kaesolev"
PERIOD_PREVIOUS = "eelmine"
PERIOD_LAST_FIVE = "viimased5"
#: The twelve months ending today (KO 18.12.2026: one period set on every tab).
PERIOD_TWELVE_MONTHS = "12kuud"
PERIOD_ALL = "koik"
#: Spans a «Küsi» question can be about; a tile on the board keeps them (docs/adr/0281 §13).
PERIOD_THREE_MONTHS = "3kuud"
PERIOD_SIX_MONTHS = "6kuud"
#: The last full week, Monday to Sunday: a number on the board can have it (docs/adr/0281 §19).
PERIOD_LAST_WEEK = "eelminenadal"
#: The value «Vali periood» submits; its two days arrive as `alates` and `kuni`
#: and are read into one ``YYYY-MM-DD..YYYY-MM-DD`` key (`from_request`).
PERIOD_CHOSEN = "vali"
PARAM_FROM = "alates"
PARAM_TO = "kuni"
#: Between the two days of a chosen period's key.
DAY_SEPARATOR = ".."

#: What the period selector offers. The default is the current year: the
#: question a lawyer opens this page with is about now, and the archive-wide
#: metrics ignore the period anyway and say so on their own cards, so the
#: default cannot quietly hide the corpus (brief 59).
DEFAULT_PERIOD = PERIOD_CURRENT


@dataclass(frozen=True)
class Period:
    """A span of whole years, all of them, or — since 18.12.2026 — of days.

    Whole years were the only span until KO asked for «Vali periood» on every
    Statistika tab (18.12.2026: «maybe you want some specific quarter»). A span
    of days carries ``first_day`` and ``last_day``; its ``start_year`` and
    ``end_year`` are the years it touches, so code that only asks "which
    years" still gets an honest answer. Figures counted by a Teema's register
    year count it by the day it arrived instead (KO 18.12.2026, ADR 0261):
    a register year cannot be cut at a day.
    """

    key: str
    label: str
    start_year: int | None
    end_year: int | None
    first_day: date | None = None
    last_day: date | None = None

    @property
    def is_day_range(self) -> bool:
        return self.first_day is not None and self.last_day is not None

    @property
    def is_all(self) -> bool:
        return self.start_year is None and self.end_year is None

    @property
    def register_label(self) -> str:
        """The period over a figure counted by the year in the Teema's number.

        «Registriaasta 2026», so it is never read as what arrived in 2026: a
        Teema can carry a 2026 number and have arrived in 2025 (KO 22.12.2026).
        A span of days counts by arrival and keeps its own label, as does «Kõik
        aastad».
        """
        if self.is_day_range or self.start_year is None or self.end_year is None:
            return self.label
        if self.start_year == self.end_year:
            return f"Registriaasta {self.start_year}"
        return f"Registriaastad {self.start_year}–{self.end_year}"

    @property
    def years(self) -> list[int]:
        if self.start_year is None or self.end_year is None:
            return []
        return list(range(self.start_year, self.end_year + 1))

    @property
    def start_date(self) -> date | None:
        if self.first_day is not None:
            return self.first_day
        return None if self.start_year is None else date(self.start_year, 1, 1)

    @property
    def end_date(self) -> date | None:
        if self.last_day is not None:
            return self.last_day
        return None if self.end_year is None else date(self.end_year, 12, 31)

    def start_datetime(self) -> datetime | None:
        start = self.start_date
        if start is None:
            return None
        return timezone.make_aware(datetime.combine(start, time.min))

    def end_datetime(self) -> datetime | None:
        """Exclusive upper bound: midnight at the start of the following year.

        Exclusive rather than ``23:59:59`` because an opinion sent at
        ``23:59:59.4`` on 31 December is a fact, and an inclusive bound built
        from a truncated second silently drops it.
        """
        end = self.end_date
        if end is None:
            return None
        return timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))

    def contains_year(self, year: int | None) -> bool:
        if year is None:
            return False
        if self.start_year is None or self.end_year is None:
            return True
        return self.start_year <= year <= self.end_year

    def contains_day(self, day: date | None) -> bool:
        """Whether a day falls inside the span — the test a dated fact is held to.

        For a span of whole years the same answer as ``contains_year(day.year)``.
        """
        if day is None:
            return False
        start, end = self.start_date, self.end_date
        if start is None or end is None:
            return True
        return start <= day <= end


def _months_back(day: date, months: int) -> date:
    """The same day ``months`` earlier, or the month's last day when it has fewer."""
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


def day_period(first: date, last: date) -> Period:
    """A span of days, keyed ``YYYY-MM-DD..YYYY-MM-DD`` so it travels as one parameter."""
    return Period(
        key=f"{first.isoformat()}{DAY_SEPARATOR}{last.isoformat()}",
        label=f"{format_estonian_date(first)}–{format_estonian_date(last)}",
        start_year=first.year,
        end_year=last.year,
        first_day=first,
        last_day=last,
    )


def twelve_months(today: date) -> Period:
    """The twelve months ending today: 19.12.2025–18.12.2026 on 18.12.2026."""
    first = _months_back(today, 12) + timedelta(days=1)
    return replace(day_period(first, today), key=PERIOD_TWELVE_MONTHS, label="Viimased 12 kuud")


def last_week(today: date) -> Period:
    """The last full week, Monday to Sunday: 21.–27.12.2026 on every day of the week after it."""
    monday = today - timedelta(days=today.weekday() + 7)
    week = day_period(monday, monday + timedelta(days=6))
    return replace(week, key=PERIOD_LAST_WEEK, label="Eelmine nädal")


def period_options(today: date) -> list[Period]:
    """The quick choices every Statistika tab offers, resolved against today.

    One set on every tab, Ülevaade included (KO 18.12.2026): this year, the
    last twelve months, the last five years and all of them. «Eelmine aasta»
    left the set then; a link that names it still reads (`parse_period`).
    """
    year = today.year
    return [
        Period(PERIOD_CURRENT, "Käesolev aasta", year, year),
        twelve_months(today),
        Period(PERIOD_LAST_FIVE, "Viimased 5 aastat", year - 4, year),
        Period(PERIOD_ALL, "Kõik aastad", None, None),
    ]


def _named_periods(today: date) -> dict[str, Period]:
    """Every period a key names: the quick choices and the ones older links carry."""
    named = {option.key: option for option in period_options(today)}
    named[PERIOD_PREVIOUS] = Period(
        PERIOD_PREVIOUS, "Eelmine aasta", today.year - 1, today.year - 1
    )
    for key, months in ((PERIOD_THREE_MONTHS, 3), (PERIOD_SIX_MONTHS, 6)):
        first = _months_back(today, months) + timedelta(days=1)
        named[key] = replace(day_period(first, today), key=key, label=f"Viimased {months} kuud")
    named[PERIOD_LAST_WEEK] = last_week(today)
    return named


def parse_period(raw: str, today: date) -> Period:
    """Read one period from the URL, falling back rather than failing.

    Also accepts an explicit ``YYYY`` or ``YYYY-YYYY``, which is what a
    drill-through link from a year bar produces. A value that cannot be read is
    the default, not an error page: a statistics URL is something people edit by
    hand and forward to each other.

    A year outside :data:`app.workflow.dates.MIN_YEAR`–:data:`MAX_YEAR` is one
    that cannot be read, and used to be accepted anyway. ``?periood=0`` and
    ``?periood=99999`` reached ``date(year, 1, 1)`` and turned the sentence
    above into a 500; ``?periood=9999`` passed that and raised on
    ``date(end_year + 1, 1, 1)`` instead. Bounding here is what makes the
    promise true rather than aspirational, and it is the same range every dated
    form in the application already enforces (CORR-02).

    It also stops ``?periood=1-99999`` building a hundred thousand integers in
    :attr:`Period.years` for a page that wants a handful.
    """
    value = (raw or "").strip()
    options = _named_periods(today)
    if value in options:
        return options[value]

    if DAY_SEPARATOR in value:
        chosen = _read_days(*value.split(DAY_SEPARATOR, 1))
        return chosen if chosen is not None else options[DEFAULT_PERIOD]

    parts = value.split("-")
    if len(parts) == 1:
        single = year_from(parts[0])
        if single is not None:
            return Period(str(single), str(single), single, single)
    elif len(parts) == 2:
        first, last = year_from(parts[0]), year_from(parts[1])
        if first is not None and last is not None and first <= last:
            return Period(f"{first}-{last}", f"{first}–{last}", first, last)

    return options[DEFAULT_PERIOD]


def _read_days(raw_first: str, raw_last: str) -> Period | None:
    """Two days, ISO or Estonian, inside the years every form accepts.

    Typed the wrong way round, they are read the right way round: the reader
    meant the days between them (coordinator review, 18.12.2026).
    """
    first, last = parse_flexible_date(raw_first), parse_flexible_date(raw_last)
    if first is None or last is None:
        return None
    if first > last:
        first, last = last, first
    if first < EARLIEST_DAY or last > LATEST_DAY:
        return None
    return day_period(first, last)


def _uuid_or_none(raw: str) -> uuid.UUID | None:
    """A hand-edited URL must not reach the database as a malformed UUID."""
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None


@dataclass(frozen=True)
class ReportingContext:
    """Who is asking, over what period, narrowed how."""

    viewer: Any
    period: Period
    today: date
    now: datetime

    record_mode: str = ""
    origin: str = ""
    owner_id: uuid.UUID | None = None
    #: Set when the URL named an owner that could not be read as a UUID. The
    #: selectors then return an empty population rather than silently ignoring
    #: the filter and showing a total that contradicts the visible chips.
    owner_unreadable: bool = False
    policy_area_key: str = ""
    stage_key: str = ""
    track: str = ""
    tag_key: str = ""
    section: str = ""
    file_type: str = ""

    #: Populated by ``filters.describe`` for the chip strip; kept on the context
    #: so a template never has to re-derive what is active.
    chips: tuple[tuple[str, str, str], ...] = field(default_factory=tuple)

    #: Answers already computed for *this* filter state. A page asks the same
    #: question several times — a denominator once per metric, a queue list once
    #: per surface — and each answer is by construction the same, so it is read
    #: once and remembered here.
    #:
    #: ``init=False`` is load-bearing rather than tidiness. The context is the
    #: filter state; ``with_period`` builds a *different* filter state with
    #: ``dataclasses.replace``, and an ``init=True`` field would hand the new
    #: state the old state's dict by reference — a denominator surviving a
    #: filter change, which is exactly the failure this must not have.
    #: ``compare=False`` keeps the frozen dataclass hashable.
    _shared: dict[str, Any] = field(default_factory=dict, init=False, compare=False, repr=False)

    def shared(self, key: str, compute: Callable[[], T]) -> T:
        """An answer that is the same for every caller on this page.

        ``key`` is written out literally at each call site and never derived
        from a function's name: ``visible_candidates`` exists twice over two
        different models and both are computed on one page, so a name-derived
        key would silently merge two populations. For the same reason no key is
        shared between counts that happen to be equal today — occurrences and
        distinct binaries are 767 apiece in production and are different facts.

        The memo lives on the filter state, so a different filter is a
        different object and cannot see it. It never outlives the request,
        because the context is built per request from ``request.GET``.
        """
        if key not in self._shared:
            self._shared[key] = compute()
        return cast("T", self._shared[key])

    def with_period(self, period: Period) -> ReportingContext:
        return replace(self, period=period)

    @property
    def has_matter_narrowing(self) -> bool:
        """Whether anything beyond the period narrows the Matter population."""
        return bool(
            self.record_mode
            or self.origin
            or self.owner_id
            or self.owner_unreadable
            or self.policy_area_key
            or self.stage_key
            or self.track
            or self.tag_key
        )

    def query_params(self, **overrides: str) -> dict[str, str]:
        """The active filters as URL parameters, ready to be re-encoded.

        Empty values are dropped so a shared link carries only what was chosen,
        and an override of ``""`` removes a dimension — which is how the chip's
        remove control is built.
        """
        params: dict[str, str] = {PARAM_PERIOD: self.period.key}
        if self.record_mode:
            params[PARAM_RECORD_MODE] = self.record_mode
        if self.origin:
            params[PARAM_ORIGIN] = self.origin
        if self.owner_id is not None:
            params[PARAM_OWNER] = str(self.owner_id)
        if self.policy_area_key:
            params[PARAM_POLICY_AREA] = self.policy_area_key
        if self.stage_key:
            params[PARAM_STAGE] = self.stage_key
        if self.track:
            params[PARAM_TRACK] = self.track
        if self.tag_key:
            params[PARAM_TAG] = self.tag_key
        if self.section:
            params[PARAM_SECTION] = self.section
        if self.file_type:
            params[PARAM_FILE_TYPE] = self.file_type

        for key, value in overrides.items():
            if value:
                params[key] = value
            else:
                params.pop(key, None)
        return params


def _requested_period(params: Any, today: date) -> Period:
    """The URL's period. «Vali periood» submits ``periood=vali&alates=…&kuni=…``."""
    raw = params.get(PARAM_PERIOD, "").strip()
    if raw == PERIOD_CHOSEN:
        chosen = _read_days(params.get(PARAM_FROM, ""), params.get(PARAM_TO, ""))
        return chosen if chosen is not None else parse_period("", today)
    return parse_period(raw, today)


def readable_period(params: Any, today: date) -> Period | None:
    """The period the parameters name, or ``None`` where the reading would fall back.

    For «Minu statistika töölaud», which stores the choice (docs/adr/0281): a page
    may open an unreadable address on its default, a stored choice may not be one
    nobody made.
    """
    raw = params.get(PARAM_PERIOD, "").strip()
    if raw == PERIOD_CHOSEN:
        return _read_days(params.get(PARAM_FROM, ""), params.get(PARAM_TO, ""))
    period = parse_period(raw, today)
    return period if raw and period.key == raw else None


def from_request(request: HttpRequest, *, today: date | None = None) -> ReportingContext:
    """Build the context for one request. The only reader of ``request.GET``."""
    return from_params(viewer_for(request), request.GET, today=today)


def from_params(viewer: Any, params: Any, *, today: date | None = None) -> ReportingContext:
    """The context for a reader and the filter parameters, wherever those are kept."""
    now = timezone.now()
    today = today or timezone.localdate()

    raw_owner = params.get(PARAM_OWNER, "").strip()
    owner_id = _uuid_or_none(raw_owner) if raw_owner else None

    return ReportingContext(
        viewer=viewer,
        period=_requested_period(params, today),
        today=today,
        now=now,
        record_mode=params.get(PARAM_RECORD_MODE, "").strip(),
        origin=params.get(PARAM_ORIGIN, "").strip(),
        owner_id=owner_id,
        owner_unreadable=bool(raw_owner) and owner_id is None,
        policy_area_key=params.get(PARAM_POLICY_AREA, "").strip(),
        stage_key=params.get(PARAM_STAGE, "").strip(),
        track=params.get(PARAM_TRACK, "").strip(),
        tag_key=params.get(PARAM_TAG, "").strip(),
        section=params.get(PARAM_SECTION, "").strip(),
        file_type=params.get(PARAM_FILE_TYPE, "").strip().upper(),
    )

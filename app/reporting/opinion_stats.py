"""What Statistika's first page says about Koda's opinions (owner, 2026-11-16).

Pure arithmetic over :mod:`app.reporting.opinions` — the one reader of sent
opinions — and :class:`~app.reporting.opinions.MatterFacts`. No query is made
here, so every figure on the page comes from the same two lists and cannot
disagree with another.

The definitions are the ones the department already reads in its register's
statistics, restated on Juristid's own records:

* **A sent opinion** is counted on the day it went out (`sent_on`), whatever
  year its Teema carries.
* **The period** is rolling months ending today, a calendar year, or two
  dates; all inclusive. Its comparison is the span just before it (3 and 6
  months, two dates) or the same dates a year earlier (12 months, a year).
* **The long-term trends** group by the Teema's own year (its reference):
  days given to answer (deadline − arrival, every Teema that has both, sent or
  not), the share sent by the deadline (sent opinions with a deadline), the
  share of Teemad on an EU instrument, and Koda's own initiatives.

Nobody is ranked: a lawyer's row is a count of what went out under their name,
in the order the page gives every breakdown (largest first).
"""

from __future__ import annotations

import calendar
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from statistics import mean, median
from typing import Any

from app.reporting.charts import PALETTE_SIZE
from app.reporting.opinions import DeclinedFact, MatterFacts, OpinionFact
from app.reporting.rounding import one_decimal, percent, whole

#: The first year of the long-term trends: the register's first year.
FIRST_YEAR = 2011

MONTHS_SHORT = (
    "jaan",
    "veebr",
    "märts",
    "apr",
    "mai",
    "juuni",
    "juuli",
    "aug",
    "sept",
    "okt",
    "nov",
    "dets",
)
MONTHS_LONG = (
    "jaanuar",
    "veebruar",
    "märts",
    "aprill",
    "mai",
    "juuni",
    "juuli",
    "august",
    "september",
    "oktoober",
    "november",
    "detsember",
)

ROLLING = {"3": 3, "6": 6, "12": 12}
DEFAULT_PERIOD = "12"
ROLLING_LABELS = {"3": "Viimased 3 kuud", "6": "Viimased 6 kuud", "12": "Viimased 12 kuud"}


def _shift_months(day: date, months: int) -> date:
    """``day`` moved by whole months, the day clamped to the month's length."""
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _first_of(months: int, end: date) -> date:
    """The first day of the ``months`` that end on ``end``.

    A month's last day ends whole months: the three months to 28.02 begin on 1.12,
    although 28.02 less three months is 28.11.
    """
    if (end + timedelta(days=1)).day == 1:
        return _shift_months(end.replace(day=1), 1 - months)
    return _shift_months(end, -months) + timedelta(days=1)


def _shift_year(day: date, years: int) -> date:
    return _shift_months(day, 12 * years)


def fmt(day: date) -> str:
    return f"{day.day:02d}.{day.month:02d}.{day.year}"


@dataclass(frozen=True)
class Period:
    key: str
    start: date
    end: date
    label: str
    previous_start: date
    previous_end: date
    comparison_label: str
    year: int | None = None
    #: Whether a comparison period means anything. «Kõik aastad» starts at the
    #: first record, so the span before it is empty and «enne 0» would say
    #: nothing true (KO 18.12.2026).
    compares: bool = True

    @property
    def span(self) -> str:
        return f"{fmt(self.start)}–{fmt(self.end)}"

    @property
    def previous_span(self) -> str:
        return f"{fmt(self.previous_start)}–{fmt(self.previous_end)}"

    def holds(self, day: date) -> bool:
        return self.start <= day <= self.end

    def held_before(self, day: date) -> bool:
        return self.previous_start <= day <= self.previous_end


def rolling_period(key: str, today: date) -> Period:
    months = ROLLING[key]
    start = _first_of(months, today)
    if months == 12:
        previous = (_shift_year(start, -1), _shift_year(today, -1))
        comparison = "Võrdlus sama perioodiga aasta varem"
    else:
        previous_end = start - timedelta(days=1)
        previous = (_first_of(months, previous_end), previous_end)
        comparison = f"Võrdlus vahetult eelnenud {months} kuuga"
    return Period(key, start, today, ROLLING_LABELS[key], previous[0], previous[1], comparison)


def year_period(year: int, today: date) -> Period:
    """A calendar year; the current year ends today, compared with the same days a year earlier."""
    end = today if year >= today.year else date(year, 12, 31)
    start = date(year, 1, 1)
    return Period(
        "aasta",
        start,
        end,
        str(year),
        _shift_year(start, -1),
        _shift_year(end, -1),
        "Võrdlus sama perioodiga aasta varem",
        year=year,
    )


def custom_period(start: date, end: date) -> Period:
    days = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    return Period(
        "vali",
        start,
        end,
        f"{fmt(start)}–{fmt(end)}",
        previous_end - timedelta(days=days - 1),
        previous_end,
        "Võrdlus vahetult eelnenud sama pika perioodiga",
    )


#: The quick choices every Statistika tab offers, in the other tabs' own words
#: (`app.reporting.context.period_options`, KO 18.12.2026, ADR 0261).
CURRENT_YEAR, TWELVE_MONTHS, LAST_FIVE, ALL_YEARS = "kaesolev", "12kuud", "viimased5", "koik"
QUICK_LABELS = {
    CURRENT_YEAR: "Käesolev aasta",
    TWELVE_MONTHS: "Viimased 12 kuud",
    LAST_FIVE: "Viimased 5 aastat",
    ALL_YEARS: "Kõik aastad",
}


def quick_period(key: str, today: date) -> Period:
    """One of the shared quick choices as this page reads periods: days and a comparison."""
    if key == CURRENT_YEAR:
        return replace(year_period(today.year, today), key=CURRENT_YEAR, label=QUICK_LABELS[key])
    if key == TWELVE_MONTHS:
        return rolling_period(DEFAULT_PERIOD, today)
    if key == LAST_FIVE:
        found = custom_period(date(max(FIRST_YEAR, today.year - 4), 1, 1), today)
        return replace(found, key=LAST_FIVE, label=QUICK_LABELS[key])
    found = custom_period(date(FIRST_YEAR, 1, 1), today)
    return replace(found, key=ALL_YEARS, label=QUICK_LABELS[ALL_YEARS], compares=False)


def _read_period(params: Any, today: date) -> Period | None:
    """The period a request names, or None when it names one that cannot be read."""
    key = str(params.get("periood", "") or "")
    if key in ROLLING:
        return rolling_period(key, today)
    if key in QUICK_LABELS:
        return quick_period(key, today)
    if key.isascii() and key.isdigit() and len(key) == 4:
        # A year as the other Statistika tabs write it (`?periood=2025`).
        if FIRST_YEAR <= int(key) <= today.year:
            return year_period(int(key), today)
        return None
    if key == "aasta":
        try:
            year = int(str(params.get("aasta", "")))
        except ValueError:
            year = 0
        if FIRST_YEAR <= year <= today.year:
            return year_period(year, today)
    if key == "vali":
        try:
            start = date.fromisoformat(str(params.get("alates", "")))
            end = date.fromisoformat(str(params.get("kuni", "")))
        except ValueError:
            start = end = None  # type: ignore[assignment]
        if start and end and start > end:
            # Typed the wrong way round: the days between them (as on the other tabs).
            start, end = end, start
        if start and end and date(FIRST_YEAR, 1, 1) <= start <= end <= today:
            return custom_period(start, end)
    return None


def parse_period(params: Any, today: date) -> Period:
    """The period a request names; anything malformed is the default (12 months)."""
    return _read_period(params, today) or rolling_period(DEFAULT_PERIOD, today)


def period_refusal(params: Any, today: date) -> str:
    """What to tell the reader when the URL named a period this page cannot list (DATA-13).

    `parse_period` still falls back to the default, but no longer silently: a
    link to a year before 2011, a day after today or a malformed range used to
    open the last 12 months under a figure that counted something else. Empty
    when the URL names no period or one that was read.
    """
    if not str(params.get("periood", "") or ""):
        return ""
    if _read_period(params, today) is not None:
        return ""
    return (
        "Aadressis olevat perioodi ei saa lugeda: arvamusi saab vaadata ajavahemikus "
        f"{fmt(date(FIRST_YEAR, 1, 1))}–{fmt(today)}. "
        "Näidatakse viimase 12 kuu arvamusi."
    )


# ---------------------------------------------------------------------------
# The period's figures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OwnerRow:
    owner: str
    count: int
    previous: int = 0
    #: `MatterFacts.owner_key`: the person counted, whatever the label (QA01-N1).
    key: str = ""

    @property
    def diff(self) -> int:
        return self.count - self.previous


def _by_owner(
    counts: Counter[str], previous: Counter[str] | None = None, labels: dict[str, str] | None = None
) -> list[OwnerRow]:
    """One row per person, counted by owner key; ``labels`` names each key."""
    labels = labels or {}
    rows = [
        OwnerRow(labels.get(key, key), count, (previous or Counter())[key], key)
        for key, count in counts.items()
        if count > 0
    ]
    return sorted(rows, key=lambda row: (-row.count, row.owner.casefold(), row.key))


@dataclass(frozen=True)
class Summary:
    """The four headline figures, each beside the comparison period's."""

    sent: int
    sent_before: int
    owners: list[OwnerRow]
    received: int
    received_before: int
    on_time: int
    with_deadline: int
    on_time_before: int
    with_deadline_before: int
    days_given: float | None
    days_given_before: float | None

    @property
    def sent_diff(self) -> int:
        return self.sent - self.sent_before

    @property
    def received_diff(self) -> int:
        return self.received - self.received_before

    @property
    def on_time_share(self) -> int | None:
        return percent(self.on_time, self.with_deadline) if self.with_deadline else None

    @property
    def on_time_share_before(self) -> int | None:
        if not self.with_deadline_before:
            return None
        return percent(self.on_time_before, self.with_deadline_before)


def _days_given(matters: list[MatterFacts], deadlines: dict[Any, date]) -> list[int]:
    days = []
    for matter in matters:
        deadline = deadlines.get(matter.matter_id)
        if deadline is None or matter.received is None:
            continue
        given = (deadline - matter.received).days
        if given >= 0:
            days.append(given)
    return days


def summary(
    facts: list[OpinionFact],
    matters: list[MatterFacts],
    deadlines: dict[Any, date],
    period: Period,
) -> Summary:
    now = [fact for fact in facts if period.holds(fact.sent_on)]
    before = [fact for fact in facts if period.held_before(fact.sent_on)]
    arrived = [m for m in matters if m.received and period.holds(m.received)]
    arrived_before = [m for m in matters if m.received and period.held_before(m.received)]
    given = _days_given(arrived, deadlines)
    given_before = _days_given(arrived_before, deadlines)
    return Summary(
        sent=len(now),
        sent_before=len(before),
        owners=_by_owner(
            Counter(fact.matter.person for fact in now),
            Counter(fact.matter.person for fact in before),
            {fact.matter.person: fact.matter.owner for fact in [*now, *before]},
        ),
        received=len(arrived),
        received_before=len(arrived_before),
        on_time=sum(1 for fact in now if fact.on_time),
        with_deadline=sum(1 for fact in now if fact.on_time is not None),
        on_time_before=sum(1 for fact in before if fact.on_time),
        with_deadline_before=sum(1 for fact in before if fact.on_time is not None),
        days_given=median(given) if given else None,
        days_given_before=median(given_before) if given_before else None,
    )


@dataclass(frozen=True)
class Segment:
    owner: str
    count: int
    height: float
    slot: int
    key: str = ""


@dataclass(frozen=True)
class MonthBar:
    label: str
    title: str
    start: date
    end: date
    total: int
    height: float
    segments: list[Segment] = field(default_factory=list)


def monthly(facts: list[OpinionFact], period: Period) -> tuple[list[MonthBar], list[str]]:
    """One bar per calendar month of the period, stacked by lawyer; and the lawyers, in order."""
    counts: dict[tuple[int, int], Counter[str]] = {}
    labels: dict[str, str] = {}
    for fact in facts:
        if period.holds(fact.sent_on):
            # Counted per person (owner key), named by the label (QA01-N1).
            labels[fact.matter.person] = fact.matter.owner
            counts.setdefault((fact.sent_on.year, fact.sent_on.month), Counter())[
                fact.matter.person
            ] += 1
    keys = sorted(
        {key for month in counts.values() for key in month},
        key=lambda key: (labels[key].casefold(), key),
    )
    slots = {key: index % PALETTE_SIZE for index, key in enumerate(keys)}
    top = max((sum(month.values()) for month in counts.values()), default=0)
    bars = []
    cursor = date(period.start.year, period.start.month, 1)
    while cursor <= period.end:
        last = date(cursor.year, cursor.month, calendar.monthrange(cursor.year, cursor.month)[1])
        month = counts.get((cursor.year, cursor.month), Counter())
        total = sum(month.values())
        bars.append(
            MonthBar(
                label=f"{MONTHS_SHORT[cursor.month - 1]} {cursor.year % 100:02d}",
                title=f"{MONTHS_LONG[cursor.month - 1]} {cursor.year}",
                start=max(cursor, period.start),
                end=min(last, period.end),
                total=total,
                height=round(100 * total / top, 2) if top else 0.0,
                segments=[
                    Segment(
                        labels[key], month[key], round(100 * month[key] / total, 2), slots[key], key
                    )
                    for key in keys
                    if month[key]
                ],
            )
        )
        cursor = last + timedelta(days=1)
    return bars, [labels[key] for key in keys]


# ---------------------------------------------------------------------------
# A closer look at the period (phase 2, 2026-11-16)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FlowBar:
    """One month: what arrived and what went out."""

    label: str
    title: str
    received: int
    sent: int
    received_height: float
    sent_height: float

    @property
    def received_css(self) -> str:
        """For CSS: a decimal point, whatever the reader's language."""
        return f"{self.received_height:.2f}"

    @property
    def sent_css(self) -> str:
        return f"{self.sent_height:.2f}"


def flow(facts: list[OpinionFact], matters: list[MatterFacts], period: Period) -> list[FlowBar]:
    """Teemad received and opinions sent, month by month over the period."""
    sent: Counter[tuple[int, int]] = Counter()
    received: Counter[tuple[int, int]] = Counter()
    for fact in facts:
        if period.holds(fact.sent_on):
            sent[(fact.sent_on.year, fact.sent_on.month)] += 1
    for matter in matters:
        if matter.received and period.holds(matter.received):
            received[(matter.received.year, matter.received.month)] += 1
    top = max([*sent.values(), *received.values()], default=0)
    bars = []
    cursor = date(period.start.year, period.start.month, 1)
    while cursor <= period.end:
        key = (cursor.year, cursor.month)
        bars.append(
            FlowBar(
                label=f"{MONTHS_SHORT[cursor.month - 1]} {cursor.year % 100:02d}",
                title=f"{MONTHS_LONG[cursor.month - 1]} {cursor.year}",
                received=received[key],
                sent=sent[key],
                received_height=round(100 * received[key] / top, 2) if top else 0.0,
                sent_height=round(100 * sent[key] / top, 2) if top else 0.0,
            )
        )
        cursor = _shift_months(cursor, 1)
    return bars


@dataclass(frozen=True)
class InstrumentRow:
    """One act type over the period."""

    key: str
    label: str
    sent: int
    width: float
    share: int
    on_time_share: int | None
    days_given: int | None
    received: int


#: The row for Teemad that hold no value in a grouping: no Õigusakt, no
#: confirmed Valdkond, no confirmed sender. Always last.
UNSET_KEY = ""


def by_group(
    facts: list[OpinionFact],
    matters: list[MatterFacts],
    deadlines: dict[Any, date],
    period: Period,
    groups: Callable[[MatterFacts], Sequence[tuple[str, str]]],
    unset_label: str,
) -> list[InstrumentRow]:
    """Sent opinions by a grouping of the Teema: count, on-time share, days given.

    A Teema in several groups counts in each, so shares may add up past 100.
    Days given is the median over the group's Teemad that arrived in the period.
    A group with nothing sent and nothing received is left out; the Teemad with
    no value form one row, last.
    """
    now = [fact for fact in facts if period.holds(fact.sent_on)]
    arrived = [m for m in matters if m.received and period.holds(m.received)]

    def of(matter: MatterFacts) -> Sequence[tuple[str, str]]:
        return groups(matter) or ((UNSET_KEY, unset_label),)

    labels: dict[str, str] = {}
    for matter in [*(fact.matter for fact in now), *arrived]:
        for key, label in of(matter):
            labels.setdefault(key, label)
    # Each opinion and Teema is put in its groups once, not once per group.
    facts_of: dict[str, list[OpinionFact]] = {}
    for fact in now:
        for key in {key for key, _ in of(fact.matter)}:
            facts_of.setdefault(key, []).append(fact)
    arrived_of: dict[str, list[MatterFacts]] = {}
    for matter in arrived:
        for key in {key for key, _ in of(matter)}:
            arrived_of.setdefault(key, []).append(matter)
    top = max((len(own) for own in facts_of.values()), default=0)
    rows = []
    for key, label in labels.items():
        own = facts_of.get(key, [])
        dated = [fact for fact in own if fact.on_time is not None]
        own_arrived = arrived_of.get(key, [])
        days = _days_given(own_arrived, deadlines)
        rows.append(
            InstrumentRow(
                key=key,
                label=label,
                sent=len(own),
                width=round(100 * len(own) / top, 2) if top else 0.0,
                share=percent(len(own), len(now)) if now else 0,
                on_time_share=(
                    percent(sum(1 for fact in dated if fact.on_time), len(dated)) if dated else None
                ),
                days_given=whole(median(days)) if days else None,
                received=len(own_arrived),
            )
        )
    return sorted(
        rows,
        key=lambda row: (row.key == UNSET_KEY, -row.sent, -row.received, row.label.casefold()),
    )


def by_instrument(
    facts: list[OpinionFact],
    matters: list[MatterFacts],
    deadlines: dict[Any, date],
    period: Period,
) -> list[InstrumentRow]:
    """Sent opinions by the Teema's act type (phase 2)."""
    rows = by_group(
        facts,
        matters,
        deadlines,
        period,
        lambda m: ((m.instrument_key or m.instrument, m.instrument),),
        "Määramata",
    )
    # The act type's key is its link; a Teema of several types has none.
    return [
        replace(row, key=row.key if row.key != row.label else "")
        for row in sorted(rows, key=lambda row: (-row.sent, -row.received, row.label.casefold()))
    ]


def by_area(
    facts: list[OpinionFact], matters: list[MatterFacts], deadlines: dict[Any, date], period: Period
) -> list[InstrumentRow]:
    """Sent opinions by confirmed Valdkond (ADR 0215)."""
    return by_group(facts, matters, deadlines, period, lambda m: m.areas, "Märkimata")


def by_sender(
    facts: list[OpinionFact], matters: list[MatterFacts], deadlines: dict[Any, date], period: Period
) -> list[InstrumentRow]:
    """Sent opinions by confirmed sender (ADR 0215)."""
    return by_group(facts, matters, deadlines, period, lambda m: m.senders, "Märkimata")


#: Days given to answer, as the bands the page shows: (upper bound, label).
PRESSURE_BANDS: tuple[tuple[int | None, str], ...] = (
    (7, "kuni 7 päeva"),
    (14, "8–14 päeva"),
    (30, "15–30 päeva"),
    (None, "üle 30 päeva"),
)


@dataclass(frozen=True)
class PressureBand:
    label: str
    count: int
    share: int
    width: float
    slot: int


@dataclass(frozen=True)
class Pressure:
    bands: list[PressureBand]
    total: int
    without: int


def pressure(matters: list[MatterFacts], deadlines: dict[Any, date], period: Period) -> Pressure:
    """How long requests gave Koda: the Teemad that arrived in the period, by days given."""
    arrived = [m for m in matters if m.received and period.holds(m.received)]
    days = _days_given(arrived, deadlines)
    counts = [0] * len(PRESSURE_BANDS)
    for given in days:
        for index, (upper, _) in enumerate(PRESSURE_BANDS):
            if upper is None or given <= upper:
                counts[index] += 1
                break
    total = len(days)
    return Pressure(
        bands=[
            PressureBand(
                label,
                counts[index],
                percent(counts[index], total) if total else 0,
                round(100 * counts[index] / total, 2) if total else 0.0,
                index,
            )
            for index, (_, label) in enumerate(PRESSURE_BANDS)
        ],
        total=total,
        without=len(arrived) - total,
    )


@dataclass(frozen=True)
class Decisions:
    """What Koda decided about the period's requests."""

    sent: int
    declined: int

    @property
    def total(self) -> int:
        return self.sent + self.declined

    @property
    def sent_share(self) -> int | None:
        return percent(self.sent, self.total) if self.total else None

    @property
    def sent_width(self) -> float:
        return round(100 * self.sent / self.total, 2) if self.total else 0.0

    @property
    def sent_css(self) -> str:
        """For CSS: a decimal point, whatever the reader's language."""
        return f"{self.sent_width:.2f}"


def decisions(facts: list[OpinionFact], declined: list[DeclinedFact], period: Period) -> Decisions:
    return Decisions(
        sent=sum(1 for fact in facts if period.holds(fact.sent_on)),
        declined=sum(1 for fact in declined if fact.when and period.holds(fact.when)),
    )


# ---------------------------------------------------------------------------
# The long-term trends, by year
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class YearBar:
    year: int
    value: float | None
    text: str
    title: str
    height: float
    partial: bool = False


@dataclass(frozen=True)
class Trend:
    key: str
    title: str
    bars: list[YearBar]
    note: str = ""

    @property
    def has_data(self) -> bool:
        return any(bar.value is not None for bar in self.bars)


def _bars(
    key: str,
    title: str,
    years: list[int],
    values: dict[int, float | None],
    texts: dict[int, str],
    titles: dict[int, str],
    today: date,
    *,
    ceiling: float | None = None,
    note: str = "",
) -> Trend:
    top = ceiling or max((v for v in values.values() if v is not None), default=0) or 1
    return Trend(
        key,
        title,
        [
            YearBar(
                year,
                values.get(year),
                texts.get(year, "—"),
                titles.get(year, f"{year}: andmed puuduvad"),
                round(100 * (values.get(year) or 0) / top, 2),
                partial=year == today.year,
            )
            for year in years
        ],
        note,
    )


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


#: The long-term trends, by key, in the page's order.
TREND_TITLES = {
    "sent": "Välja saadetud arvamused aastate lõikes",
    "days": "Arvamuse esitamiseks antud aeg päevades",
    "ontime": "Tähtaegselt esitatud arvamuste osakaal",
    "eu": "Otseselt ELiga seotud teemade osakaal",
    "koda": "Koja omaalgatused aastate lõikes",
}


def trends(
    facts: list[OpinionFact],
    matters: list[MatterFacts],
    deadlines: dict[Any, date],
    *,
    first: int,
    last: int,
    today: date,
) -> list[Trend]:
    years = list(range(first, last + 1))
    by_year: dict[int, list[MatterFacts]] = {year: [] for year in years}
    for matter in matters:
        if matter.year in by_year:
            by_year[matter.year].append(matter)
    sent_by_year = Counter(fact.sent_on.year for fact in facts)
    facts_by_topic_year: dict[int, list[OpinionFact]] = {year: [] for year in years}
    for fact in facts:
        if fact.matter.year in facts_by_topic_year:
            facts_by_topic_year[fact.matter.year].append(fact)

    sent: dict[int, float | None] = {year: sent_by_year.get(year, 0) for year in years}
    sent_titles = {
        year: f"{year}: {_plural(int(sent[year] or 0), 'arvamus', 'arvamust')}" for year in years
    }

    given_values: dict[int, float | None] = {}
    given_texts: dict[int, str] = {}
    given_titles: dict[int, str] = {}
    on_time_values: dict[int, float | None] = {}
    on_time_texts: dict[int, str] = {}
    on_time_titles: dict[int, str] = {}
    eu_values: dict[int, float | None] = {}
    eu_texts: dict[int, str] = {}
    eu_titles: dict[int, str] = {}
    koda_values: dict[int, float | None] = {}
    koda_titles: dict[int, str] = {}
    for year in years:
        topics = by_year[year]
        days = _days_given(topics, deadlines)
        if days:
            given_values[year] = median(days)
            given_texts[year] = str(whole(median(days)))
            given_titles[year] = (
                f"{year}: mediaan {whole(median(days))} päeva, keskmine {whole(mean(days))} päeva"
                f" · {_plural(len(days), 'teema', 'teemat')}"
            )
        else:
            given_values[year] = None
        dated = [fact for fact in facts_by_topic_year[year] if fact.on_time is not None]
        if dated:
            on_time = sum(1 for fact in dated if fact.on_time)
            on_time_values[year] = 100 * on_time / len(dated)
            on_time_texts[year] = f"{percent(on_time, len(dated))}%"
            on_time_titles[year] = (
                f"{year}: tähtaegselt {percent(on_time, len(dated))}%"
                f" · {on_time}/{len(dated)} arvamusest"
            )
        else:
            on_time_values[year] = None
        if topics:
            eu = sum(1 for matter in topics if matter.is_eu)
            eu_values[year] = 100 * eu / len(topics)
            eu_texts[year] = f"{percent(eu, len(topics))}%"
            eu_titles[year] = (
                f"{year}: ELiga seotud {percent(eu, len(topics))}% · {eu} / {len(topics)} teemast"
            )
            koda = sum(1 for matter in topics if matter.koda_initiative)
            koda_values[year] = koda
            koda_titles[year] = (
                f"{year}: Koja omaalgatused {koda}"
                f" · {percent(koda, len(topics))}% kõigist teemadest ({koda} / {len(topics)})"
            )
        else:
            eu_values[year] = None
            koda_values[year] = None

    return [
        _bars(
            "sent",
            TREND_TITLES["sent"],
            years,
            sent,
            {year: str(int(sent[year] or 0)) for year in years},
            sent_titles,
            today,
        ),
        _bars(
            "days",
            TREND_TITLES["days"],
            years,
            given_values,
            given_texts,
            given_titles,
            today,
            note="mediaan",
        ),
        _bars(
            "ontime",
            TREND_TITLES["ontime"],
            years,
            on_time_values,
            on_time_texts,
            on_time_titles,
            today,
            ceiling=100,
        ),
        _bars(
            "eu",
            TREND_TITLES["eu"],
            years,
            eu_values,
            eu_texts,
            eu_titles,
            today,
        ),
        _bars(
            "koda",
            TREND_TITLES["koda"],
            years,
            koda_values,
            {year: str(int(v)) for year, v in koda_values.items() if v is not None},
            koda_titles,
            today,
        ),
    ]


# ---------------------------------------------------------------------------
# Rekordid
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordPeriod:
    """One year or month that holds a record: what a record card links to (UX-008).

    ``month`` is set for the record month and ``None`` for a year.
    """

    label: str
    year: int
    month: int | None = None


@dataclass(frozen=True)
class Record:
    title: str
    value: str
    when: str
    #: The trend the record was read from (``sent``, ``ontime``, ``days``,
    #: ``koda``, ``eu``), or ``month`` for the record month.
    source: str = ""
    #: Every period that holds the record, in order: a tie keeps them all.
    periods: tuple[RecordPeriod, ...] = ()


def _best(
    values: dict[Any, float | None], *, lowest: bool = False
) -> tuple[float, list[Any]] | None:
    present = {key: value for key, value in values.items() if value is not None}
    if not present:
        return None
    best = min(present.values()) if lowest else max(present.values())
    return best, [key for key, value in present.items() if value == best]


def _when(keys: list[Any]) -> str:
    shown = ", ".join(str(key) for key in keys[:3])
    return shown if len(keys) <= 3 else f"{shown} +{len(keys) - 3}"


def _years(keys: list[Any]) -> tuple[RecordPeriod, ...]:
    return tuple(RecordPeriod(str(year), int(year)) for year in keys)


def records(facts: list[OpinionFact], found: list[Trend], today: date) -> list[Record]:
    """The six records, over the same years the trends show; a tie names every year.

    Each record keeps every year or month that holds it (`Record.periods`), so
    the page can link each of them, a tie included.

    Zero and unknown are kept apart (ADR 0214 §7, «Zero and unknown»):
    a year whose value is unknown (``None``, «andmed puuduvad») never holds a
    record, but a measured zero is a value like any other. It decides the
    lowest record — a median of 0 days (the deadline fell on the day the topic
    arrived) is the shortest time given. A highest record needs a positive
    value: when every year's count or share is 0 nothing was achieved and no
    year is named, while the trend itself still prints each 0.
    """
    by_key = {trend.key: trend for trend in found}
    out: list[Record] = []

    def values(key: str, *, complete: bool) -> dict[int, float | None]:
        return {
            bar.year: bar.value
            for bar in by_key[key].bars
            if bar.value is not None and (not complete or bar.year < today.year)
        }

    def highest(key: str, *, complete: bool) -> tuple[float, list[Any]] | None:
        best = _best(values(key, complete=complete))
        return best if best and best[0] > 0 else None

    best = highest("sent", complete=False)
    if best:
        out.append(
            Record(
                "Välja saadetud arvamuste rekordaasta",
                _plural(int(best[0]), "arvamus", "arvamust"),
                _when(best[1]),
                "sent",
                _years(best[1]),
            )
        )
    years = {bar.year for bar in by_key["sent"].bars}
    months = Counter(
        (fact.sent_on.year, fact.sent_on.month)
        for fact in facts
        if fact.sent_on.year in years
        and (fact.sent_on.year, fact.sent_on.month) < (today.year, today.month)
    )
    best_month = _best({key: float(count) for key, count in months.items()})
    if best_month:
        held = sorted(best_month[1])
        labels = [f"{MONTHS_LONG[month - 1]} {year}" for year, month in held]
        out.append(
            Record(
                "Välja saadetud arvamuste rekordkuu",
                _plural(int(best_month[0]), "arvamus", "arvamust"),
                _when(labels),
                "month",
                tuple(
                    RecordPeriod(label, year, month)
                    for label, (year, month) in zip(labels, held, strict=True)
                ),
            )
        )
    best = highest("ontime", complete=True)
    if best:
        out.append(
            Record(
                "Suurima tähtaegselt esitatud arvamuste osakaaluga aasta",
                f"{one_decimal(best[0])}%".replace(".", ","),
                _when(best[1]),
                "ontime",
                _years(best[1]),
            )
        )
    best = _best(values("days", complete=True), lowest=True)
    if best:
        out.append(
            Record(
                "Lühima arvamuse esitamiseks antud tähtajaga aasta",
                f"{whole(best[0])} päeva",
                _when(best[1]),
                "days",
                _years(best[1]),
            )
        )
    best = highest("koda", complete=False)
    if best:
        out.append(
            Record(
                "Koja omaalgatuste rekordaasta",
                str(int(best[0])),
                _when(best[1]),
                "koda",
                _years(best[1]),
            )
        )
    # A share, so an unfinished year may not win it: the first Teemad of January
    # could make it 100%. The counts above only grow, so they may name this year.
    best = highest("eu", complete=True)
    if best:
        out.append(
            Record(
                "ELiga otseselt seotud teemade rekordaasta",
                f"{whole(best[0])}%",
                _when(best[1]),
                "eu",
                _years(best[1]),
            )
        )
    return out

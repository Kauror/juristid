"""How a date is written and read in this application.

One format reaches the reader: ``7.9.2026``. Day, month, year, dots, no leading
zeros — what an Estonian writes on paper, and what the department writes in the
register it is moving off. Nothing here changes storage: the database holds
``DateField`` and the API of every service still takes and returns
``datetime.date`` (specification 3.10).

Why this is not left to the browser
-----------------------------------
``<input type="date">`` renders in the *browser's* locale, not the page's. A
lawyer whose Windows install is US-English got ``mm/dd/yyyy`` on a form whose
every other word is Estonian, and typed ``7.9.2026`` into it — which that
control reads as the 9th of July. No server-side setting can reach that widget,
which is why the input is an ordinary text box with a calendar of our own
(static/js/app.js).

Why input is flexible and output is not
---------------------------------------
Reading accepts every unambiguous way somebody might write the date down,
including ISO — links, bookmarks and saved queries from before this module
carry ``2026-09-07`` and must keep working. Writing produces exactly one form,
so two dates on the same screen are never written two ways.

Nothing here guesses. ``09/07/2026`` is refused rather than resolved: it means
September in one country and July in another, and a system that picks one is
wrong half the time without ever saying so.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from django.db.models import Q
from django.utils import timezone

#: What ``forms.DateField`` accepts. Order matters only for ambiguity, and none
#: of these are ambiguous with each other: a dotted date is day-first and a
#: dashed one is ISO.
#:
#: ``%d.%m.%Y`` covers both ``07.09.2026`` and ``7.9.2026`` — Python's
#: ``strptime`` accepts an unpadded number for ``%d`` and ``%m``, which is the
#: single reason this list is two entries and not four.
#:
#: **No ``%d.%m.%y``** (QA26-DUP-06). Python's ``%y`` puts 69–99 in the 1900s,
#: so ``1.1.99`` saved as 1999 while the datepicker and every filter read 2099.
#: A two-digit year is read by :func:`parse_estonian_date` alone
#: (`widgets.EstonianDateField.to_python`), with its one century.
ESTONIAN_DATE_INPUT_FORMATS: tuple[str, ...] = (
    "%d.%m.%Y",
    "%Y-%m-%d",
)

#: What the reader sees, and what a `placeholder` promises.
ESTONIAN_DATE_PLACEHOLDER = "pp.kk.aaaa"

#: The message a refused date carries. Says what to type rather than what was
#: wrong with what was typed: "Enter a valid date" leaves somebody who wrote
#: ``9/7/2026`` no wiser about why.
ESTONIAN_DATE_ERROR = "Kirjuta kuupäev kujul 7.9.2026."

#: QA-03 / F-05, R23-01: the month a day did not fit, in the inessive.
_MONTHS_IN = (
    "jaanuaris",
    "veebruaris",
    "märtsis",
    "aprillis",
    "mais",
    "juunis",
    "juulis",
    "augustis",
    "septembris",
    "oktoobris",
    "novembris",
    "detsembris",
)


def impossible_date_message(value: str | None) -> str | None:
    """Why a date written in the right form is still not a day, or None.

    «31.11.2026» is already «kujul 7.9.2026»; telling its writer to type it that
    way sends them to retype the same thing. A day past the month's end names
    the month's length («novembris on 30 päeva»), 29.2 of a common year says the
    year is not a leap year, and a month past 12 says so. Anything not in the
    form at all is None: the format message is the right one for that. A real
    day outside the years this application records is told the range.
    """
    stripped = (value or "").strip()
    dotted = _DOTTED.match(stripped)
    iso = _ISO.match(stripped)
    if dotted:
        day, month, year = (int(part) for part in dotted.groups())
        if len(dotted.group(3)) == 2:
            year += _CENTURY
    elif iso:
        year, month, day = (int(part) for part in iso.groups())
    else:
        return None
    if not 1 <= month <= 12:
        return f"Kuud {month} ei ole: kuu on 1–12."
    import calendar

    length = calendar.monthrange(year, month)[1]
    if 1 <= day <= length:
        from app.workflow.dates import DAY_OUT_OF_RANGE, MAX_YEAR, MIN_YEAR

        return None if MIN_YEAR <= year <= MAX_YEAR else DAY_OUT_OF_RANGE
    if month == 2 and day == 29:
        return f"{year}. aasta ei ole liigaasta: veebruaris on 28 päeva."
    return f"Sellist kuupäeva ei ole: {_MONTHS_IN[month - 1]} on {length} päeva."


#: `7.9.2026`, `07.09.2026`, `7.9.26`. Anchored, so `7.9.2026x` is refused
#: rather than silently truncated.
_DOTTED = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$")

#: `2026-09-07`, and `2026-9-7` as ``forms.DateField``'s ``%Y-%m-%d`` always
#: took it. Nothing else ISO allows: `20260907` and `2026-W36-1` were read by
#: `datetime.date.fromisoformat` behind ``parse_date`` in a URL and refused by
#: every form (FUNA-10).
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")

#: Two-digit years land in the current century. The register runs from 2011 and
#: this application will not outlive 2099; a sliding window would be a rule
#: nobody could predict from the box they typed into.
_CENTURY = 2000


def last_of_n_days(today: date, days: int) -> date:
    """The last date of «N päeva» counted from ``today``: N dates, today included.

    «Järgmised 30 päeva» on 18.11 ends on 17.12. The owner's decision of
    2026-10-14 (docs/adr/0158 §4 amendment, ADR 0159 §5); the one reading of
    that rule, so Minu asjad's band, the register's «Tähtaeg 30 päeva jooksul»
    and Jõustumised cannot count the same day differently (QA26-DUP-05).
    """
    return today + timedelta(days=days - 1)


def format_estonian_date(value: date | None) -> str:
    """``7.9.2026``. Empty string for nothing, never the word "None".

    Written by hand rather than with ``strftime``: the directive that drops a
    leading zero is ``%-d`` on Linux and ``%#d`` on Windows, and this codebase
    is developed on one and deployed on the other.
    """
    if value is None:
        return ""
    return f"{value.day}.{value.month}.{value.year}"


def format_estonian_day(value: date) -> str:
    """``7.9``: the same day without its year, where the year is beside it."""
    return f"{value.day}.{value.month}"


def parse_estonian_date(value: str | None) -> date | None:
    """``7.9.2026`` or ``07.09.2026`` to a real date, or None.

    Impossible dates are None, not an approximation: ``31.02.2026`` is somebody
    mistyping, and the 28th is not what they meant.
    """
    if not value:
        return None
    match = _DOTTED.match(value.strip())
    if match is None:
        return None
    day, month, year = (int(part) for part in match.groups())
    if len(match.group(3)) == 2:
        year += _CENTURY
    try:
        return date(year, month, day)
    except ValueError:
        return None


class DateReading(NamedTuple):
    """What a typed date turned out to be: nothing, a day, or not a day.

    Three answers, because two callers need all three. A filter treats *not a
    day* as "empty the list and show what was typed"; a POST treats it as a
    refusal. Both need to tell it apart from *nothing*, which means "no date"
    and is an ordinary answer (ENG-046).
    """

    value: date | None
    invalid: bool

    @property
    def empty(self) -> bool:
        return self.value is None and not self.invalid


def read_flexible_date(value: str | None) -> DateReading:
    """Estonian first, then ISO: **the one reader of a typed or linked date** (FUNA-10).

    A date box (`widgets.EstonianDateField.to_python`) and a URL filter
    (`parse_flexible_date`) both read through here, so no string is a day in
    one and a refusal in the other — ``2026-12-24`` was a day to the form and
    nothing to the bare Estonian parser, ``20260907`` a day to a URL and a
    refusal to every form.

    **A day outside `app.workflow.dates.EARLIEST_DAY`–`LATEST_DAY` is not a
    usable day here either.** A box always refused it; an address passed
    ``31.12.9999`` on to a query that adds a day to it, which has no answer.
    """
    from app.workflow.dates import is_supported_day

    stripped = (value or "").strip()
    if not stripped:
        return DateReading(None, invalid=False)
    if "\x00" in stripped:
        return DateReading(None, invalid=True)
    parsed = parse_estonian_date(stripped) or _parse_iso(stripped)
    if parsed is not None and not is_supported_day(parsed):
        parsed = None
    return DateReading(parsed, invalid=parsed is None)


def _parse_iso(value: str) -> date | None:
    """``2026-09-07`` to a day. ``2026-02-30`` is None, as ``30.02.2026`` is:
    the same mistake typed two ways is the same answer."""
    match = _ISO.match(value)
    if match is None:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_flexible_date(value: str | None) -> date | None:
    """Estonian first, then ISO. For query parameters, not for form fields.

    Forms declare ``input_formats`` and get this behaviour from Django. A URL
    has no form behind it, and ``?tahtaeg_alates=`` has to read both a link a
    lawyer edited by hand and one the application generated before this module
    existed.

    ``None`` for both *empty* and *not a day*, and never raises. A caller that
    has to tell those apart — anything that writes — reads
    `read_flexible_date` instead.
    """
    return read_flexible_date(value).value


#: The one-letter weekday, Monday first. Estonian: esmaspäev, teisipäev,
#: kolmapäev, neljapäev, reede, laupäev, pühapäev.
#:
#: A letter rather than a name because the deadline lists print it in a 60px
#: cell beside the date, where the question it answers is "is that a working
#: day" and nothing more (design handoff 1a).
WEEKDAY_LETTERS: tuple[str, ...] = ("E", "T", "K", "N", "R", "L", "P")


#: The weekday spelled out, for a group heading that names one day. Estonian
#: weekday names are lower case in running text; these are printed in a heading
#: that upper-cases itself, so they are stored as written and cased by the page.
WEEKDAY_NAMES: tuple[str, ...] = (
    "esmaspäev",
    "teisipäev",
    "kolmapäev",
    "neljapäev",
    "reede",
    "laupäev",
    "pühapäev",
)


def weekday_name(value: date | None) -> str:
    return "" if value is None else WEEKDAY_NAMES[value.weekday()]


def weekday_letter(value: date | None) -> str:
    return "" if value is None else WEEKDAY_LETTERS[value.weekday()]


def short_day_month(value: date | None) -> str:
    """``28.08``. Zero-padded, because these are read in a column."""
    return "" if value is None else f"{value.day:02d}.{value.month:02d}"


def start_of_local_day(value: date) -> datetime:
    """The first moment of a local (Europe/Tallinn) day, as an aware datetime.

    What a day-granular bound on a timestamp column compares against:
    ``occurred_at >= start_of_local_day(first)`` and
    ``occurred_at < start_of_local_day(last + 1 day)`` is exactly «on a local
    day from first to last», and unlike ``occurred_at__date`` it is a plain
    range the column's index can answer — the ``__date`` spelling casts every
    row to a local date first, and the planner cannot estimate that.

    Local midnight always exists here: daylight saving changes at 03:00/04:00.
    """
    return timezone.make_aware(datetime.combine(value, time.min))


def local_day_range(field: str, first: date, last: date | None = None) -> Q:
    """``field`` falls on a Europe/Tallinn day from ``first`` to ``last``, both included.

    The one spelling of «a timestamp on a local day» (2026-10-28 audit, A-01).
    The same rows as ``{field}__date__gte=first`` and ``{field}__date__lte=last``,
    written as a half-open range on the timestamp itself: at or after the first
    local moment of ``first``, and before the first local moment of the day after
    ``last`` (`start_of_local_day`). The ``__date`` spelling casts every row to a
    local date before comparing — ``("col" AT TIME ZONE 'Europe/Tallinn')::date``
    — so no index on the column can answer it (JPERF-005, D-01). ``last=None``
    is open-ended.

    Across daylight saving the two agree because each bound is a local
    midnight made aware in the zone of that very day: the day DST ends is 25
    hours long and the day it starts 23, and the range is exactly those hours.
    """
    condition = Q(**{f"{field}__gte": start_of_local_day(first)})
    if last is not None:
        condition &= Q(**{f"{field}__lt": start_of_local_day(last + timedelta(days=1))})
    return condition


def end_of_month(value: date) -> date:
    """The last day of the calendar month ``value`` falls in.

    Written by hand rather than with ``calendar.monthrange`` because the one
    thing that can go wrong here is December: the first of the *next* month is
    January of the *next* year, and an arithmetic that forgets it produces a
    month thirteen. Two callers share it — Osakond's *Eesolev* and Ülevaade's
    *Tähtajad* — and a month boundary computed twice is a month boundary that
    eventually disagrees with itself.
    """
    first_next = date(
        value.year + (1 if value.month == 12 else 0),
        1 if value.month == 12 else value.month + 1,
        1,
    )
    return first_next - timedelta(days=1)


def add_months(value: date, months: int) -> date:
    """``value`` plus ``months`` calendar months, clamped to the shorter month.

    «1 kuu» is a calendar month and not thirty days, because that is what
    somebody who picks it means: a round opened on the 15th collects until the
    15th. The only place the two readings can disagree is the end of a month,
    and the rule there is the one every calendar keeps — 31 January plus one
    month is 28 February, or 29 in a leap year, because there is no 31st to
    land on.

    Written here rather than with `dateutil.relativedelta` for the reason
    :func:`end_of_month` is written by hand: the dependency is not in this
    project and one function of month arithmetic does not earn one.

    Only `Tagasisidet ootame kuni`'s quick choices call it today, and it is in
    this module rather than beside them because a second copy of month
    arithmetic is a second copy that eventually rounds a day differently
    (docs/adr/0086 §2).
    """
    total = value.month - 1 + months
    year = value.year + total // 12
    month = total % 12 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def short_range(start: date | None, end: date | None) -> str:
    """``27.08–31.08``, the way a group header states the window it holds.

    An en dash, which is what a range takes in Estonian typography, and no
    spaces around it — the two dates are one token in a header that is already
    carrying a title and a link.
    """
    if start is None or end is None:
        return ""
    if start == end:
        return short_day_month(start)
    return f"{short_day_month(start)}–{short_day_month(end)}"

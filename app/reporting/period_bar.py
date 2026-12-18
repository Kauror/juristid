"""One filter bar for every Statistika tab (KO 18.12.2026).

Ülevaade and the year-based tabs (Seis, Teemad, Tegevus) used to draw their
period and person controls two different ways: chips with two dropdowns on
Ülevaade; a segmented strip, a row of every year and a «Vastutaja» select
inside «+ Filter» elsewhere. The owner asked for one, «unified, similar to use».

The bar is the same on every tab, left to right:

* the shared quick periods (`context.period_options`, ADR 0261);
* «Vali aasta ▾» — every year, newest first, the chosen one named on the chip;
* «Vali periood ▾» — two days;
* then, at the far end, the person: «Kõik juristid ▾».

Each tab builds a :class:`PeriodBar` from its own state — Ülevaade from its
opinion figures, the others from the reporting context — and one template
(`templates/reporting/_period_bar.html`) draws it. Every choice is a link or a
GET form, so the state stays in the URL.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlencode

from app.reporting import context as ctx
from app.reporting.context import ReportingContext

ALL_PEOPLE = "Kõik juristid"
PICK_YEAR = "Vali aasta"
PICK_DAYS = "Vali periood"


@dataclass(frozen=True)
class Choice:
    label: str
    url: str
    active: bool = False
    #: Someone who no longer works here: quieter, after those who do.
    former: bool = False
    #: The first of them, set off by a rule.
    starts_former: bool = False


@dataclass(frozen=True)
class PeriodBar:
    quick: tuple[Choice, ...]
    years: tuple[Choice, ...]
    #: «Vali periood»: where it submits, what it carries, and the days shown.
    form_action: str
    carried: tuple[tuple[str, str], ...]
    chosen_start: date | None = None
    chosen_end: date | None = None
    chosen_label: str = ""
    min_day: date | None = None
    max_day: date | None = None
    people: tuple[Choice, ...] = ()
    person_label: str = ALL_PEOPLE

    @property
    def year_choice(self) -> Choice | None:
        return next((year for year in self.years if year.active), None)

    @property
    def chosen_active(self) -> bool:
        return self.chosen_start is not None

    @property
    def person_active(self) -> bool:
        return self.person_label != ALL_PEOPLE


def _query(params: dict[str, str]) -> str:
    return "?" + urlencode({key: value for key, value in params.items() if value})


def for_context(
    context: ReportingContext,
    years: Sequence[Any],
    owners: Sequence[Any],
    name: Callable[[Any], str],
    *,
    form_action: str = "",
    owner_name: str = "",
) -> PeriodBar:
    """The bar for Seis, Teemad and Tegevus, from the page's reporting context.

    ``years`` are `filters.available_years`; ``owners`` the people the owner
    filter offers, named by ``name``.
    """
    period = context.period
    quick = tuple(
        Choice(
            label=option.label,
            url=_query(context.query_params(**{ctx.PARAM_PERIOD: option.key})),
            active=option.key == period.key,
        )
        for option in ctx.period_options(context.today)
    )
    year_choices = tuple(
        Choice(label=year.label, url=f"?{year.query}", active=year.active) for year in years
    )
    if period.key.isdigit() and not any(year.active for year in year_choices):
        # A year with nothing in it yet (an old link): still named on «Vali aasta».
        mine = Choice(label=period.key, url=_query(context.query_params()), active=True)
        year_choices = tuple(
            sorted((*year_choices, mine), key=lambda year: year.label, reverse=True)
        )
    years_known = [int(year.label) for year in year_choices if year.label.isdigit()]
    chosen = period.is_day_range and period.key != ctx.PERIOD_TWELVE_MONTHS
    if not chosen and not any(c.active for c in (*quick, *year_choices)) and not period.is_all:
        # A span of years from a drill-through («2018–2024»): said on «Vali periood».
        chosen = period.start_date is not None
    people = (
        Choice(
            label=ALL_PEOPLE,
            url=_query(context.query_params(**{ctx.PARAM_OWNER: ""})),
            active=context.owner_id is None,
        ),
        *(
            Choice(
                label=name(owner),
                url=_query(context.query_params(**{ctx.PARAM_OWNER: str(owner.pk)})),
                active=context.owner_id == owner.pk,
            )
            for owner in owners
        ),
    )
    if context.owner_id is not None and not any(p.active for p in people[1:]) and owner_name:
        # Someone the picker no longer offers (a colleague who has left): still named.
        people = (
            *people,
            Choice(
                label=owner_name,
                url=_query(context.query_params()),
                active=True,
                former=True,
                starts_former=True,
            ),
        )
    active_person = next((p.label for p in people[1:] if p.active), ALL_PEOPLE)
    return PeriodBar(
        quick=quick,
        years=year_choices,
        form_action=form_action,
        carried=tuple(
            (key, value) for key, value in context.query_params().items() if key != ctx.PARAM_PERIOD
        ),
        chosen_start=period.start_date if chosen else None,
        chosen_end=period.end_date if chosen else None,
        chosen_label=period.label if chosen else "",
        # The days the date fields offer: the first register year to today.
        min_day=date(min(years_known), 1, 1) if years_known else ctx.EARLIEST_DAY,
        max_day=context.today,
        people=people,
        person_label=active_person,
    )


def for_opinions(
    found: Any,
    url: Callable[..., str],
    *,
    quick_labels: dict[str, str],
    period_query: dict[str, str],
    jurist_rows: Sequence[tuple[str, str, bool, bool]],
    carried: Sequence[tuple[str, str]],
    first_year: int,
    form_action: str,
) -> PeriodBar:
    """The bar for Ülevaade, from its opinion figures (`opinion_views.Figures`).

    ``url(**params)`` links to the page with its trend range kept;
    ``period_query`` is the page's own period as URL parameters, kept when the
    person changes; ``jurist_rows`` the lawyer picker's rows.
    """
    period, jurist = found.period, found.jurist
    twelve = period.key == "12"
    quick = tuple(
        Choice(
            label=label,
            url=url(periood="" if key == "12kuud" else key, jurist=jurist),
            active=period.key == key or (key == "12kuud" and twelve),
        )
        for key, label in quick_labels.items()
    )
    years = tuple(
        Choice(
            label=str(year),
            url=url(periood="aasta", aasta=str(year), jurist=jurist),
            active=period.key == "aasta" and period.year == year,
        )
        for year in range(found.last_year, first_year - 1, -1)
    )
    # The last 3 and 6 months, and any two days, are said on «Vali periood».
    chosen = period.key not in (*quick_labels, "aasta", "12")
    people = tuple(
        Choice(
            label=label,
            url=url(**period_query, jurist=key),
            active=jurist == key,
            former=former,
            starts_former=starts_former,
        )
        for key, label, former, starts_former in jurist_rows
    )
    return PeriodBar(
        quick=quick,
        years=years,
        form_action=form_action,
        carried=tuple(carried),
        chosen_start=period.start if chosen else None,
        chosen_end=period.end if chosen else None,
        # Two days are written the way the other tabs write them.
        chosen_label=(
            ctx.day_period(period.start, period.end).label
            if period.key == ctx.PERIOD_CHOSEN
            else period.label
        )
        if chosen
        else "",
        min_day=date(first_year, 1, 1),
        max_day=found.today,
        people=people,
        person_label=found.jurist_label if jurist else ALL_PEOPLE,
    )

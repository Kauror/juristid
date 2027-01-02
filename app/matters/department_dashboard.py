"""Osakond's read model — what is going on across the lawyers, and where it stands.

The department page's populations live here. It served *Osakonna töö* when that
was a surface of its own; since the merge it and :mod:`app.matters.overview`
are the two read models one page composes, and the composition is
:mod:`app.matters.department` (docs/adr/0049).

* **Seis** — five risks, then what went out this week and what is being
  written (docs/adr/0149), each opening exactly its rows where a list can.
* **Mida meeskond teeb** — the Meeskond table, one row per member of the
  department, plus the work carried outside it and the work carried by
  nobody. Head only.
* **Mis on ees** — Eesolev, the department's real deadlines in five windows.
* **Mis on tehtud** — Tehtud, what came out of a period the reader chooses,
  narrowable by row kind. Head only.
* the *Uued teemad* and *Aruandlus* rail blocks.

Four rules run through every function here.

**Authorization before arithmetic.** Every queryset starts from
``visible_to(user)``. A department head sees RESTRICTED content because
``DEPARTMENT_HEAD`` is a role the central authorization already entitles — not
because this module decided so, and nothing here re-implements ``visibility ==
NORMAL or …``. Point the same functions at a specialist and they return the
specialist's authorized world. Whether the *manager* sections are built at all
is a separate question, decided by the caller from the authenticated role.

**Every number opens the list it counted.** Each figure is defined *as* register
parameters; the count is those parameters run through the register's own filter
pipeline and the link is those parameters as a query string. A count and a
drill-through that disagree is the failure this discipline exists to prevent
(``register_population``, master specification 18.9). Three columns count
history the register cannot express as a current state, and those carry no link
at all — an honest number beats a link to a different list.

**Definitions are imported, never restated.** Overdue, this week, "no next
action", "still drafting", "a real deadline" all come from
:mod:`app.matters.dashboard` and :mod:`app.matters.work_items`. Two similar
definitions in two files is how two screens start disagreeing about the same
Matter, and the head is precisely the person who would notice and stop trusting
both. It is also why one business fact has one definition *within* this module:
the team table's year column and Aruandlus's «Saadetud arvamusi» read one
population over one window, and the equality is asserted.

**This is not a staff evaluation.** Every column is a count of observable
states. There is no ranking, no score, no rate, no percentage and no colour
grading of people. Lawyers are listed alphabetically, and that ordering is
load-bearing: sorting the table by any of its numbers would turn an oversight
tool into a leaderboard, which is both forbidden (specification 18.8) and the
fastest way to make the underlying data worth gaming. A count of open matters is
inventory — one of them can be a two-line monitoring note and the next a year of
consultation — so it measures neither effort nor performance and is never
labelled as if it did.

What the page no longer carries, and where it went
--------------------------------------------------

Nothing that was dropped lost its path:

* *Ülevaatus või ootamine vajab pilku* is ``?too=ulevaatamiseks`` on the
  register, and its rows are in the intervention list on the same page;
* per-lawyer *recently received* is ``?vastutaja=…&saabus_alates=…``;
* *Aktiivne teema ilma hetkeseisuta* is ``?hetkeseis=puudub``, and the full
  picture is Statistika → Andmekvaliteet;
* the *Vajab sekkumist* rail block restated four counts the main column already
  lists as rows, and *Koormus* asked the question the Meeskond table answers
  with more of the answer (docs/adr/0049).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from django.db.models import Count, QuerySet
from django.urls import reverse
from django.utils import timezone

from app.accounts.naming import disambiguated_names
from app.accounts.selectors import department_workers
from app.core.dates import (
    DateReading,
    end_of_month,
    format_estonian_date,
    local_day_range,
    read_flexible_date,
    short_day_month,
    short_range,
    weekday_name,
)
from app.intelligence.enums import WorkVictoryStatus
from app.intelligence.models import MatterWorkVictory
from app.matters import work_items as wi
from app.matters.activity import work_activity_between
from app.matters.dashboard import (
    active_matters,
    drafting_matters,
    without_next_action,
)
from app.matters.enums import MatterDataClass, RecordMode
from app.matters.models import Entry, Matter
from app.matters.register_filters import (
    OPEN_FULL,
    OPINION_DRAFTING,
    VICTORY_PARAM,
    WORK_PARAM,
    register_population,
    register_url,
)
from app.matters.seis_help import (
    DEPT_DRAFTING_HELP,
    DEPT_NO_ACTION_HELP,
    DEPT_OVERDUE_HELP,
    DEPT_SENT_HELP,
    DEPT_UNASSIGNED_HELP,
    DEPT_WEEK_HELP,
    FigureHelp,
    counted,
    dept_unreviewed_help,
)
from app.matters.selectors import MISSING
from app.reporting import opinions
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from app.submissions.workspace import reportable_opinions

#: How far back "recently arrived" reaches. A fortnight, because a department
#: review is a fortnightly conversation.
INCOMING_WINDOW_DAYS = 14

#: The one row that carries work the department can see and nobody in the
#: department holds. A bucket rather than a person: the people behind it are not
#: colleagues of this department, and a page that lists them by name says they
#: are (docs/adr/0036, amendment of 2026-09-11).
OUTSIDE_DEPARTMENT_NAME = "Väljaspool osakonda"


def _open_full() -> dict[str, Any]:
    """The register filters that mean "open FULL" (`register_filters.OPEN_FULL`)."""
    return dict(OPEN_FULL)


def _by_owner(queryset: QuerySet[Matter]) -> dict[Any, int]:
    """Count one authorized population per owner, in one query.

    The aggregate deliberately runs over a **re-wrapped** query rather than
    over the population directly, because the populations arriving here are not
    all the same shape. Some carry an ``Exists`` annotation; some have had
    ``.distinct()`` applied by ``visible_to``; all carry Matter's
    ``Meta.ordering``. Each of those leaks into a ``values().annotate()``
    aggregate in its own way — an annotation and an ordering column both end up
    in the GROUP BY, which splits one person's total across several rows, and a
    result that is silently split still looks like a number.

    Restricting an unannotated, unordered query to the authorized primary keys
    gives a GROUP BY of exactly ``owner_id`` whatever came in. Authorization is
    not weakened: the inner query is the authorized one, and the outer can only
    see rows it returned.
    """
    grouped = (
        Matter.objects.filter(pk__in=queryset.values("pk"))
        .order_by()
        .values("owner_id")
        .annotate(total=Count("id"))
    )
    return {row["owner_id"]: row["total"] for row in grouped}


# ---------------------------------------------------------------------------
# Seis — the manager's risk strip
#
# Not general counters. Five states somebody can act on this morning, each one a
# link to exactly the rows it counted (design handoff, Osakond §1), then two
# informational figures: the opinions out this week and the ones being written
# (docs/adr/0149).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeisFigure:
    """One number on the risk strip, with the list it opens.

    ``url`` is empty for a figure the application cannot open exactly. That is
    rare and deliberate: an honest number beats a link to a different list, and
    it is the same treatment the team table's three historical columns get
    (`_column_url`, master specification 18.9).
    """

    key: str
    value: int
    caption: str
    url: str
    #: `danger`, `warning` or empty. Emphasis only: the caption beside every
    #: figure says what it is, so nothing here is carried by colour alone.
    tone: str = ""
    #: What the figure counts, in words, drawn as an `i` beside it
    #: (app/matters/seis_help.py). Every Osakond figure sets one; Saabunud's
    #: figures, which share this dataclass, leave it empty.
    help: FigureHelp | None = None
    #: Drawn only while it counts something, even where the strip shows its
    #: zeros (`show_zeros`). Owner's brief of 6 November 2026, UI-05: on
    #: Osakond exactly three figures — «tähtajaga teemat sel nädalal»,
    #: «vastutajata», «uut läbi vaatamata» — leave the strip whole at 0, with
    #: their `i` and their place in the row, and come back on their own when
    #: positive. The count, the caption and the link are untouched.
    hidden_at_zero: bool = False


#: How far back "recently arrived, nobody has looked" reaches.
UNREVIEWED_WINDOW_DAYS = INCOMING_WINDOW_DAYS


def _unreviewed_params(today: date) -> dict[str, Any]:
    """«Uued saabunud, läbi vaatamata», as register parameters.

    There is no *triaged* flag on a Matter and this deliberately does not invent
    one. What the register can say, and what a department head actually means by
    the phrase, is: it arrived in the last fortnight, nobody has taken it, and
    nobody has said what happens to it. Three stored facts, no new column, and a
    link that opens exactly those rows.

    The word is «läbi vaatamata». Never «triaaž» (design handoff, wording).

    «Viimase 14 päeva» is 14 dates, today included (`last_days`; the owner's
    «N päeva = N kuupäeva» rule, docs/adr/0159 §5). It was ``today − 14``, which
    is 15 dates under an `i` that says 14 (audit r99 DATA-09).
    """
    return {
        **_open_full(),
        "vastutaja": MISSING,
        "tegevus": MISSING,
        "saabus_alates": format_estonian_date(last_days(today, UNREVIEWED_WINDOW_DAYS)),
        "saabus_kuni": format_estonian_date(today),
    }


def _arrived_this_week_params(today: date) -> dict[str, Any]:
    return {
        **_open_full(),
        "saabus_alates": format_estonian_date(wi.start_of_iso_week(today)),
        "saabus_kuni": format_estonian_date(today),
    }


def _no_action_params() -> dict[str, Any]:
    """«Järgmise tegevuseta», as register parameters.

    The register's own `?tegevus=puudub`, which resolves through
    `selectors.filter_by_next_action` to the same reader-scoped population
    `app.matters.dashboard.without_next_action` describes — an open FULL Matter
    carrying no open instruction. Expressed as parameters rather than as a
    queryset so the figure counts and the link opens one query, like every
    other figure on the strip.
    """
    return {**_open_full(), "tegevus": MISSING}


def _drafting_params() -> dict[str, Any]:
    """«Arvamust koostamisel», as register parameters — `drafting_matters`' own population."""
    return {**_open_full(), "arvamus": OPINION_DRAFTING}


def sent_submissions(user: Any, *, since: date, until: date | None = None) -> QuerySet[Submission]:
    """Opinions Koda actually sent inside a window, for this reader.

    ``Submission.objects.visible_to`` rather than a filter on the Matter: a
    submission carries its own visibility override and may be stricter than the
    file it belongs to (app/submissions/models.py).

    Compared on the **local** date. `sent_at` is a timestamp and Estonia is two
    or three hours ahead of UTC, so a letter sent at half past midnight belongs
    to the day the sender was living in.
    """
    # Opinions: an official «no comments» answer is not one (docs/adr/0174),
    # by the exclusion the list behind «Saadetud arvamusi» applies too.
    #
    # Real data only (`Matter.real_data`, docs/adr/0024): the rows sit under a
    # count the one reader takes over real Teemad (`opinions.opinion_facts`), so
    # a TEST Teema's letter was a row the number beside it did not count
    # (audit r99 CODE-02).
    queryset = reportable_opinions(
        Submission.objects.visible_to(user).filter(
            status=SubmissionStatus.SENT,
            sent_at__isnull=False,
            matter__data_class=MatterDataClass.REAL,
        )
    )
    # As a range on the timestamp (`local_day_range`), which is the same local
    # dates and which the `sent_at` index can answer (2026-10-17 audit, JPERF-005).
    return queryset.filter(local_day_range("sent_at", since, until))


def closed_matters(user: Any, *, since: date, until: date | None = None) -> QuerySet[Matter]:
    """Teemad that ended inside a window, for this reader — *Tehtud*'s «suletud».

    Closed now (``is_open`` false) with a closure date inside the window on the
    local calendar, current work only (``RecordMode.FULL``). One definition, so
    *Tehtud*'s digest and *Muudatused*' «Lõpetatud teemad» count one population
    (docs/adr/0159, amendment of 2026-10-30): the digest lists it capped at
    :data:`DIGEST_LIMIT` and counts it whole, and Muudatused counts the same.

    Real data only (docs/adr/0024): *Tehtud* is the period's output, and the
    sent count beside it already leaves TEST Teemad out (audit r99 CODE-02).
    """
    return (
        Matter.objects.visible_to(user)
        .real_data()
        .filter(
            local_day_range("closed_at", since, until),
            is_open=False,
            record_mode=RecordMode.FULL,
        )
    )


def seis_figures(
    user: Any,
    today: date | None = None,
    *,
    items: list[wi.WorkItem] | None = None,
    facts: list[Any] | None = None,
) -> list[SeisFigure]:
    """The strip, in the head's reading order: what is late, then what is loose.

    Every count runs through the register's own filter pipeline over the
    parameters that *are* its definition, so the number and the list behind it
    are one query rather than two similar ones (`register_population`, master
    specification 18.9).

    ``items`` is the page's single unnarrowed read of the work model, offered so
    that the two `?too=` figures here do not each read it again. It changes no
    number: it is the same list `register_population` would otherwise fetch for
    the same reader on the same day.
    """
    today = today or timezone.localdate()
    population = Matter.objects.visible_to(user)

    def count(params: dict[str, Any]) -> int:
        return register_population(
            user, params, today=today, population=population, shared_items=items
        ).count()

    overdue = {**_open_full(), WORK_PARAM: wi.WORK_OVERDUE}
    this_week = {**_open_full(), WORK_PARAM: wi.WORK_DEADLINE_THIS_WEEK}
    unassigned = {**_open_full(), "vastutaja": MISSING}
    unreviewed = _unreviewed_params(today)
    no_action = _no_action_params()

    week_count = count(this_week)
    unreviewed_count = count(unreviewed)
    # Sent opinions from the one reader (docs/adr/0214 §6): the same count
    # Statistika prints, and the list it links to holds exactly these.
    facts = facts if facts is not None else opinions.opinion_facts(user)
    week_start = wi.start_of_iso_week(today)
    sent_count = len(opinions.sent_between(facts, week_start, today))
    drafting_count = drafting_matters(user).count()

    # Captions and explanations: UX package of 2026-10-28. «tähtaeg sel
    # nädalal» became «tähtajaga teemat sel nädalal» because it counts Matters,
    # and «arvamust välja» became «arvamust saadetud» because it counts sent
    # letters; every figure carries an `i` saying what it counts
    # (app/matters/seis_help.py). No population, count or link changed.
    return [
        SeisFigure(
            "overdue",
            count(overdue),
            "üle tähtaja",
            register_url(**overdue),
            "danger",
            help=DEPT_OVERDUE_HELP,
        ),
        SeisFigure(
            "week",
            week_count,
            counted(week_count, "tähtajaga teema sel nädalal", "tähtajaga teemat sel nädalal"),
            register_url(**this_week),
            help=DEPT_WEEK_HELP,
            hidden_at_zero=True,
        ),
        SeisFigure(
            "unassigned",
            count(unassigned),
            "vastutajata",
            register_url(**unassigned),
            "warning",
            help=DEPT_UNASSIGNED_HELP,
            hidden_at_zero=True,
        ),
        SeisFigure(
            "unreviewed",
            unreviewed_count,
            counted(unreviewed_count, "uus läbi vaatamata", "uut läbi vaatamata"),
            register_url(**unreviewed),
            "warning",
            help=dept_unreviewed_help(UNREVIEWED_WINDOW_DAYS),
            hidden_at_zero=True,
        ),
        # «Uut sel nädalal» stood here. It is arrival, not risk — a file that
        # came in on Tuesday is on the strip whether or not anything is wrong
        # with it — and it is a row of *Uued teemad* in the rail, where the rest
        # of the arrival picture already is. What replaced it is the state a
        # head can actually act on: an open file nobody has said what happens to
        # (design handoff C §3.2).
        SeisFigure(
            "no_action",
            count(no_action),
            "järgmise tegevuseta",
            register_url(**no_action),
            "warning",
            help=DEPT_NO_ACTION_HELP,
        ),
        # Linked to Statistika's list of sent opinions over exactly this week,
        # Monday to today: the list holds what the figure counts (DS-24).
        SeisFigure(
            "sent",
            sent_count,
            counted(sent_count, "arvamus saadetud sel nädalal", "arvamust saadetud sel nädalal"),
            opinions.rows_url(week_start, today),
            help=DEPT_SENT_HELP,
        ),
        # Information, not a warning: no tone. The team table's ARVAMUS
        # KOOSTAMISEL column counts the same `drafting_matters` per owner, so this
        # is that column's total, and the link is the register's own
        # `?arvamus=koostamisel` over open FULL Matters — the population the
        # selector is (docs/adr/0149 §2).
        SeisFigure(
            "drafting",
            drafting_count,
            counted(drafting_count, "arvamus koostamisel", "arvamust koostamisel"),
            register_url(**_drafting_params()),
            help=DEPT_DRAFTING_HELP,
        ),
    ]


# ---------------------------------------------------------------------------
# Meeskond
#
# One row per member of the department — and a name on it says exactly that,
# which is why the two rows that are not people are not given one
# (docs/adr/0036, amendment of 2026-09-11).
#
# The same refusal the module opens with: this is inventory and attention,
# never workload and never a ranking. Alphabetical, and that ordering is
# load-bearing.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StatCell:
    """One number in the team table."""

    value: int
    #: Empty where the register cannot express this column. A number with no
    #: link is honest; a link to a list that does not match it is not.
    url: str = ""
    tone: str = ""
    #: First column of a group, and therefore the one that draws the hairline
    #: separating "right now" from "last week" from "this year".
    sep: bool = False
    #: What this number is, in words, for a reader who cannot see the column
    #: heading above it. The grid is a grid rather than a `<table>` — its rows
    #: are links — so no header is *associated* with any cell, and each one has
    #: to name itself. It carries the group as well, because two columns are
    #: both called `ARVAMUSI VÄLJA` and only the group tells them apart.
    label: str = ""

    @property
    def is_zero(self) -> bool:
        return self.value == 0


@dataclass(frozen=True)
class TeamRow:
    """One colleague's row, one of the two exceptional rows, or the total.

    Four states, and they are four rather than one flag with four meanings
    because they are four different facts about who carries the work:

    * a named row — a current department worker, `department_workers()`;
    * ``is_outside_department`` — the owner is somebody, and that somebody is
      not a current department worker. One bucket, never a person;
    * ``is_unassigned`` — there is no owner at all;
    * ``is_total`` — the sum of the three above.
    """

    key: str
    name: str
    initials: str
    cells: tuple[StatCell, ...]
    is_self: bool = False
    is_outside_department: bool = False
    is_unassigned: bool = False
    is_total: bool = False
    #: What the row is *shown* as: a colleague's first name, lengthened only
    #: where two colleagues share it (`app.accounts.naming`). ``name`` stays the
    #: whole display name — the row's identity and its `title`. Empty on the
    #: rows that are not a person, which show ``name``.
    label: str = ""
    url: str = ""


#: The columns, in the order they are read, with the group each belongs to and
#: whether it opens that group.
#: `now` is the current portfolio, `week` is what moved in the previous week and
#: `year` is the running total. The headings above them say which is which,
#: because a number about last week beside a number about right now is two
#: different questions in one row (design handoff, Osakond §2).
TEAM_COLUMNS: tuple[tuple[str, str, str, bool], ...] = (
    ("open", "AVATUD", "now", False),
    ("overdue", "ÜLE TÄHTAJA", "now", False),
    ("week", "TÄHTAEG SEL NÄD", "now", False),
    ("no_action", "TEGEVUSETA", "now", False),
    ("drafting", "ARVAMUS KOOSTAMISEL", "now", False),
    ("changed", "TEEMADES MUUDATUSI", "week", True),
    ("sent_week", "ARVAMUSI VÄLJA", "week", False),
    ("sent_year", "ARVAMUSI VÄLJA", "year", True),
)

#: Which columns are emphasised, and how. The values are the stylesheet's own
#: modifier suffixes rather than words the template maps: a template that
#: translated "danger" into "bad" would be a second naming of one idea, and the
#: contract test that checks every class in a template has a rule cannot see
#: through such a mapping (static/css/ux.css, tests/test_ui_contract.py).
#:
#: Nothing is emphasised by colour alone: the column heading above the number
#: says what it counts.
_COLUMN_TONE: dict[str, str] = {"overdue": "bad", "week": "warn"}


def previous_week(today: date) -> tuple[date, date]:
    """Monday to Sunday of the week before the one ``today`` falls in."""
    start = wi.start_of_iso_week(today) - timedelta(days=7)
    return start, start + timedelta(days=6)


def reporting_year(today: date) -> tuple[date, date]:
    """The calendar year, both ends, as the one window the year columns share.

    The calendar year and not a reporting year of its own: this asks what was
    finished, and a 2019 file whose opinion went out in March is March's work
    (app/matters/dashboard.py makes the same distinction).

    Both ends, so that the window is exactly `sent_at__year=<year>` — which is
    what the destination list filters on when a reader follows «Saadetud
    arvamusi». A window ending today would count one thing and open another.
    """
    return date(today.year, 1, 1), date(today.year, 12, 31)


def _matters_changed_by_owner(user: Any, start: date, end: date) -> dict[Any, int]:
    """How many of each person's files had substantive work done in one window.

    «Teemades muudatusi · eelmine nädal». The one work-activity vocabulary
    `app.matters.activity` owns — the facts «Viimane tegevus» and «Muutusteta
    30 p» read — asked as *existence in the window* rather than as the latest
    date (`activity.work_activity_between`, docs/adr/0134). It used to borrow
    `Teema käik`'s event list, which answers what belongs in the history: that
    counted a standalone `Hetkeseis` change, a document upload, an importer's
    step and a later-removed entry as work, and missed a dated `Kaasamine` and a
    `+ Märge`, so one Matter could be «changed last week» in this table and
    «Muutusteta 30 p» in the rail beside it (RULE-02).

    Distinct **Matters**, not acts: a file somebody wrote three notes on moved
    once as far as this column is concerned. Every source is scoped to this
    reader before it is counted, so a record restricted below a visible Matter
    adds nothing.

    Grouped by the Matter's owner, like every other column here. This table
    answers "who is carrying what", so work on a colleague's file counts for
    whoever carries it — the alternative would be a second, actor-based table
    beside an owner-based one, reading almost the same and disagreeing.
    """
    grouped = (
        work_activity_between(
            Matter.objects.visible_to(user).without_onenote_archive(), user, start, end
        )
        .order_by()
        .values("owner_id")
        .annotate(total=Count("id", distinct=True))
    )
    return {row["owner_id"]: row["total"] for row in grouped}


def _sent_by_owner(
    user: Any, *, since: date, until: date | None = None, facts: list[Any] | None = None
) -> dict[Any, int]:
    """Opinions sent in a window, grouped by whose file they went out on.

    **Opinions**, not files carrying one. It counted Matters, which is a
    different number the moment a file produces two opinions in a year — and
    the same population is printed twice on the department page, as the team
    table's `ARVAMUSI VÄLJA` total and as Aruandlus's `Saadetud arvamusi`. Two
    counts of one business fact that disagree is exactly what the reconciliation
    test now forbids (design handoff C §4, brief §19).

    The aggregate runs over a re-wrapped, unordered query for the reason
    :func:`_by_owner` gives: `Meta.ordering` and any annotation on the incoming
    query leak into the GROUP BY and split one total across rows.
    """
    # From the one reader of sent opinions (docs/adr/0214 §6), grouped by the
    # Teema's current owner — the same population Statistika counts.
    facts = facts if facts is not None else opinions.opinion_facts(user)
    counted: dict[Any, int] = {}
    for fact in opinions.sent_between(facts, since, until):
        counted[fact.matter.owner_id] = counted.get(fact.matter.owner_id, 0) + 1
    return counted


def department_colleague_names(
    extra: Any = (), *, workers: Callable[[], Iterable[Any]] | None = None
) -> dict[Any, str]:
    """What Osakond calls each colleague, keyed by primary key (QA-04, 1.12.2026).

    One ladder for the whole page — the people table, «Tehtud» and the calendar legend
    and popovers — so one colleague is never «Marko» in one block and «Marko Udras» in
    the next. First names, as the department addresses each other, lengthened only for a
    first name two people share (`app.accounts.naming`). The population is the current
    workers plus ``extra``: anybody else a block names (a former colleague who closed a
    Teema), so a shared first name is lengthened everywhere it appears on the page.
    ``workers`` — the page's one read of the current workers (Osakond reads them once for
    the table, Tehtud and the calendar); without it they are read here.
    """
    current = list(department_workers()) if workers is None else list(workers())
    return disambiguated_names([*current, *extra])


def team_rows(
    user: Any,
    today: date | None = None,
    *,
    items: list[wi.WorkItem] | None = None,
    facts: list[Any] | None = None,
    workers: Callable[[], Iterable[Any]] | None = None,
) -> list[TeamRow]:
    """Every current department worker, the two exceptional rows, and the total.

    **A named row means "this person is a current member of the department".**
    It is `app.accounts.selectors.department_workers()` and nothing else — the
    same rule the persona list and every assignment control read, so the page
    that says who the team is and the dropdown that hands work to the team
    cannot drift about who belongs to it.

    Owning a file confers nothing. It used to: the population was the active
    caseworkers *unioned with everybody appearing in any column*, so a
    communications colleague, a technical account or a departed lawyer became a
    named row on the strength of one Matter and read as a member of the legal
    team (docs/adr/0036, amendment of 2026-09-11).

    Their work does not disappear with their name. Every count whose owner is
    somebody outside the department is aggregated into one anonymous
    `Väljaspool osakonda` row — an owner who is not a colleague and no owner at
    all are two different states, so it is a second row rather than a wider
    `Vastutajata` — and `Kokku` is still the sum of everything above it.

    Nine grouped queries plus one for the people — not one per person per
    column, and not one per outside owner either: the bucket is the
    already-grouped dictionaries summed in Python over their non-worker keys, so
    the query count is independent of how many people are in it. The real
    department is small enough that the naive shape would work and still be
    wrong: a query count that grows with the number of colleagues is a page that
    degrades exactly when somebody is hired.

    The total row is computed as the sum of the rows above it rather than as a
    tenth set of queries, so the two cannot disagree — and the same figures
    appear on the Seis strip, which is asserted rather than assumed
    (tests/test_ux_pass.py).
    """
    today = today or timezone.localdate()
    week_start, week_end = previous_week(today)
    year_start, year_end = reporting_year(today)
    # One read of the sent-opinion facts for both windows (docs/adr/0214 §6).
    facts = facts if facts is not None else opinions.opinion_facts(user)

    active = active_matters(user)
    # The page's own read when it has one — the same list, for the same reader
    # on the same day, which is why the Seis strip and this table are obliged to
    # agree and now cannot even in principle disagree by reading twice.
    items = items if items is not None else wi.work_items(user, today=today)
    counts = {
        "open": _by_owner(active),
        "overdue": _by_owner(
            active.filter(
                pk__in=wi.work_population_ids(user, wi.WORK_OVERDUE, today=today, items=items)
            )
        ),
        "week": _by_owner(
            active.filter(
                pk__in=wi.work_population_ids(
                    user, wi.WORK_DEADLINE_THIS_WEEK, today=today, items=items
                )
            )
        ),
        "no_action": _by_owner(without_next_action(user)),
        "drafting": _by_owner(drafting_matters(user)),
        "changed": _matters_changed_by_owner(user, week_start, week_end),
        "sent_week": _sent_by_owner(user, since=week_start, until=week_end, facts=facts),
        # The whole calendar year, both ends, so this column and Aruandlus's
        # «Saadetud arvamusi» are one window as well as one population. Bounded
        # at today they would have disagreed about a letter somebody dated
        # forward, which is the kind of one-row difference nobody can explain
        # afterwards (`reporting_year`).
        "sent_year": _sent_by_owner(user, since=year_start, until=year_end, facts=facts),
    }

    # The department's current members, alphabetically, from the one definition
    # of that the application has. Everybody on it, whether or not they are
    # carrying anything today: this table is the roster as well as the workload,
    # and a colleague with an honest row of dashes is a fact about the week.
    people = list(department_workers() if workers is None else workers())
    worker_ids = {person.pk for person in people}
    # **First names, as the department addresses each other** — `Marko`, not
    # `Marko Udras` beside `Ireen` and `Sandra` — lengthened only for a first
    # name two colleagues share (`app.accounts.naming`). The full name stays
    # reachable as the row's `title`.
    names = department_colleague_names(workers=lambda: people)

    def label_of(column_label: str, group: str) -> str:
        if group == "week":
            return f"{column_label.capitalize()} · eelmine nädal"
        if group == "year":
            return f"{column_label.capitalize()} · {today.year}"
        return column_label.capitalize()

    def cell(column: str, sep: bool, label: str, owner_id: Any) -> StatCell:
        value = counts[column].get(owner_id, 0)
        return StatCell(
            value=value,
            url=_column_url(column, owner_id),
            tone=_COLUMN_TONE.get(column, "") if value else "",
            sep=sep,
            label=label,
        )

    rows = [
        TeamRow(
            key=str(person.pk),
            name=person.display_name,
            label=names.get(person.pk, ""),
            initials=person.initials,
            cells=tuple(
                cell(column, sep, label_of(label, group), person.pk)
                for column, label, group, sep in TEAM_COLUMNS
            ),
            is_self=person.pk == getattr(user, "pk", None),
            # The person's desk, not the register filtered by owner. A register
            # row answers "what is this Matter"; the question a head clicks a
            # name to ask is "what is on this person's desk", and that is a
            # different page (design handoff, Minu asjad §A). The register is
            # still one click further on, from that page's own footer link.
            #
            # One's own row goes to `Minu asjad` rather than to one's own
            # person page. They render identically — `person_work` resolves
            # `is_self` — but the address a person keeps for their own desk is
            # the short one.
            url=(
                reverse("matters:my_work")
                if person.pk == getattr(user, "pk", None)
                else reverse("matters:person_work", kwargs={"pk": person.pk})
            ),
        )
        for person in people
    ]

    # Work the department can see whose owner is not one of the department's
    # people: a colleague in another unit, a technical account, a lawyer who has
    # left. One aggregate row rather than a row each, because the fact worth
    # printing is that the work sits outside the team — not who in particular is
    # holding it, which this table would be saying is a colleague.
    #
    # Summed from the dictionaries the columns were already grouped into, so the
    # number of people in the bucket costs no query at all.
    outside = {
        column: sum(
            total
            for owner_id, total in by_owner.items()
            if owner_id is not None and owner_id not in worker_ids
        )
        for column, by_owner in counts.items()
    }
    # Only when it has something to say. A row of dashes under the team would
    # read as a population that exists and is idle; the honest rendering of "no
    # work sits outside the department" is no row.
    if any(outside.values()):
        rows.append(
            TeamRow(
                key="valjaspool",
                name=OUTSIDE_DEPARTMENT_NAME,
                # No initials and no link. Both would be a person — and the
                # register has no way to say "owned by anybody who is not in the
                # department", so a link here could only open some other list.
                # An honest number with nothing behind it beats a link to the
                # wrong set of Matters (`_column_url`, master specification
                # 18.9).
                initials="",
                cells=tuple(
                    StatCell(
                        value=outside[column],
                        tone=_COLUMN_TONE.get(column, "") if outside[column] else "",
                        sep=sep,
                        label=label_of(label, group),
                    )
                    for column, label, group, sep in TEAM_COLUMNS
                ),
                is_outside_department=True,
            )
        )

    # Work nobody carries. Its own row rather than an omission: it is on nobody's
    # personal list by definition, which is exactly why it has to be on this one.
    #
    # Never merged with the row above it. «Nobody has this» and «somebody has
    # this, and they are not one of us» are two different things to do something
    # about, and one of them has a name to go and ask.
    rows.append(
        TeamRow(
            key="vastutajata",
            name="Vastutajata",
            initials="!",
            cells=tuple(
                cell(column, sep, label_of(label, group), None)
                for column, label, group, sep in TEAM_COLUMNS
            ),
            is_unassigned=True,
            url=register_url(**_open_full(), vastutaja=MISSING),
        )
    )

    rows.append(
        TeamRow(
            key="kokku",
            name="Kokku",
            initials="",
            cells=tuple(
                StatCell(
                    value=sum(row.cells[index].value for row in rows),
                    tone=_COLUMN_TONE.get(column, "")
                    if sum(row.cells[index].value for row in rows)
                    else "",
                    sep=sep,
                    label=f"Kokku — {label_of(label, group).lower()}",
                )
                for index, (column, label, group, sep) in enumerate(TEAM_COLUMNS)
            ),
            is_total=True,
        )
    )
    return rows


def _column_url(column: str, owner_id: Any) -> str:
    """The list one cell opens, or nothing where the register cannot say it.

    Three columns count history — what changed last week, what went out last
    week, what has gone out this year — and the register lists *Matters* by
    their current state. A link there would open a list that does not match the
    number above it, which is worse than no link at all (Stage-2F brief 35).
    """
    owner = owner_id if owner_id is not None else MISSING
    base = {**_open_full(), "vastutaja": owner}
    if column == "open":
        return register_url(**base)
    if column == "overdue":
        return register_url(**base, too=wi.WORK_OVERDUE)
    if column == "week":
        return register_url(**base, too=wi.WORK_DEADLINE_THIS_WEEK)
    if column == "no_action":
        return register_url(**base, tegevus=MISSING)
    if column == "drafting":
        return register_url(**base, arvamus=OPINION_DRAFTING)
    return ""


# ---------------------------------------------------------------------------
# Eesolev
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UpcomingGroup:
    """One window of the department's deadlines, and the list it opens."""

    key: str
    label: str
    items: list[wi.WorkItem]
    starts: date
    ends: date | None

    @property
    def count(self) -> int:
        """Deadlines in the window, which is what *Eesolev* discloses.

        Two dated obligations on one file are two rows, so this is the number
        the window's own «kõik N» control states: it opens N rows, and a count
        of files would be describing a different population from the one it
        reveals. `matter_count` is the register's answer to the same window and
        stays beside it rather than replacing it.
        """
        return len(self.items)

    @property
    def matter_count(self) -> int:
        """Files in the window, which is what the register would list.

        Not on the panel any more — the per-window control stopped being a link
        to the register when the window became a disclosure — but still the
        honest count for `url`, and the pair the window's own tests hold apart.
        """
        return len({item.matter_id for item in self.items})

    @property
    def rendered(self) -> list[wi.WorkItem]:
        """The rows the window's disclosure draws: all of them, up to `UPCOMING_LIMIT`.

        «kõik N» still counts every deadline in the window. Past the cap the
        window says how many it shows and opens the rest where they are all
        listed — the register narrowed to exactly this window (`url`) — rather
        than drawing thousands of rows behind one click (2026-10-17 audit,
        JPERF-005: 3,500 rows and 1.7 MB at 10,000 open Matters).
        """
        return self.items[:UPCOMING_LIMIT]

    @property
    def beyond_cap(self) -> int:
        """How many of the window's deadlines the disclosure does not draw."""
        return max(0, self.count - UPCOMING_LIMIT)

    @property
    def range_label(self) -> str:
        """``30.08–06.09``, or ``alates 01.10`` where the window has no end.

        Only the last window is open-ended. `short_range` returns nothing at all
        for a half-open interval — correctly, since it states a range — so the
        one group that has a first day and no last day states that instead of
        printing a blank where every group above it prints its dates
        (design handoff C, frame C).
        """
        if self.ends is None:
            return f"alates {short_day_month(self.starts)}"
        return short_range(self.starts, self.ends)

    @property
    def is_far(self) -> bool:
        """The open-ended window. It is headed differently, and nothing else."""
        return self.ends is None

    @property
    def disclosure_key(self) -> str:
        """The window's remembered-block key — its kind, never its dates (docs/adr/0194)."""
        return UPCOMING_DISCLOSURE_KEYS[self.key]

    @property
    def is_empty_window(self) -> bool:
        """True where the interval holds no days at all.

        *Käesoleva nädala ülejäänud päevad* on a Saturday and a Sunday, and *Ülejäänud kuu* when
        next week's Sunday is the last day of its month: each would begin after
        it ended. It holds nothing by construction, and the panel omits it
        rather than printing a heading over an interval read backwards.
        """
        return self.ends is not None and self.starts > self.ends

    @property
    def url(self) -> str:
        """The register, narrowed to exactly this window of real deadlines.

        `?too=tahtaeg-vahemik` with the window's own two dates, so what the
        register lists for a window is exactly that window rather than a
        superset that happens to contain it (app/matters/work_items.py).

        No longer rendered: the window's own control opens the rows in place
        instead of leaving the page. Kept because it is the one expression of a
        window's boundaries the register can be *asked*, and the partition is
        asserted through it — `register_population` answering `matter_count` for
        every window is a check no comparison rewritten in a test could be
        (tests/test_deadline_grouping.py).
        """
        params: dict[str, Any] = {
            **_open_full(),
            "too": wi.WORK_DEADLINE_WINDOW,
            "too_alates": format_estonian_date(self.starts),
        }
        if self.ends is not None:
            params["too_kuni"] = format_estonian_date(self.ends)
        return register_url(**params)


#: How many rows one *Eesolev* window draws when opened (`UpcomingGroup.rendered`).
#: A hundred deadlines in one window is beyond any working department's week;
#: the cap exists for the scale where every open file has a date ahead, and the
#: window's heading still counts them all (2026-10-17 audit, JPERF-005).
UPCOMING_LIMIT = 100

#: The windows are cut here rather than where they are rendered, because three
#: of the six boundaries are the kind that look obvious and are not: *ülejäänud
#: nädal* is empty at the weekend, *järgmine nädal* is the **next ISO week** but
#: never begins before the day after tomorrow, and *ülejäänud kuu* is the rest
#: of whatever month that Sunday falls in — which can be the month after this
#: one, and can be nothing at all.
UPCOMING_WINDOWS: tuple[str, ...] = ("tana", "homme", "nadala_lopp", "nadal", "kuu", "kaugemal")

#: Each window's remembered-block key (app/accounts/disclosures.py). Semantic —
#: the window's *kind*, never its dates — so a reader who folded *Järgmine
#: nädal* finds it folded next Monday too, when it holds a different week.
UPCOMING_DISCLOSURE_KEYS: dict[str, str] = {
    "tana": "department.upcoming.today",
    "homme": "department.upcoming.tomorrow",
    "nadala_lopp": "department.upcoming.remaining_week",
    "nadal": "department.upcoming.next_week",
    "kuu": "department.upcoming.rest_month",
    "kaugemal": "department.upcoming.far",
}


def upcoming_windows(today: date) -> tuple[tuple[str, str, date, date | None], ...]:
    """The six consecutive windows *Eesolev* holds: key, heading, first, last.

    Consecutive and exhaustive by construction. Each begins the day after the
    previous one ends — an empty window "ends" the day before it begins — and
    the last has no end, so a future real deadline lands in exactly one of them:
    never in two, never in none. That is asserted over every day of several
    years rather than assumed (`tests/test_deadline_grouping.py`). A deadline
    recorded as a month, a quarter or a year is not a day, so it is in none of
    the windows with a last day and always in *Kaugemal* until its period ends —
    never *Homme* because its month begins tomorrow (`WorkItem.in_window`,
    docs/adr/0122 §2).

    * *Täna*, then *Homme* — headed by tomorrow's weekday, as it always was.
    * *Käesoleva nädala ülejäänud päevad* — the day after tomorrow to Sunday of **this** ISO week.
      Fri–Sun on a Wednesday, Sunday alone on a Friday, and empty on a Saturday
      (tomorrow is Sunday) and on a Sunday (tomorrow is next week's Monday).
    * *Järgmine nädal* — Monday to Sunday of the **next** ISO week, except that
      it never begins before the day after tomorrow: on a Sunday tomorrow is
      that Monday and is *Homme*, so the week is Tuesday to Sunday. Never both.
    * *Ülejäänud kuu* — what is left of the calendar month next week's Sunday
      falls in, from the Monday after it. The meaning it has had since
      docs/adr/0049 §5 (not "thirty days"). When that Sunday is the month's last
      day nothing is left and the window is empty; it no longer runs on through
      the whole of the following month, which the old cut did and its own
      docstring said it did not.
    * *Kaugemal* — everything after.
    """
    tomorrow = today + timedelta(days=1)
    week_end = wi.end_of_iso_week(today)
    rest_of_week_start = tomorrow + timedelta(days=1)
    next_week_end = week_end + timedelta(days=7)
    next_week_start = max(week_end + timedelta(days=1), rest_of_week_start)
    month_start = next_week_end + timedelta(days=1)
    month_end = end_of_month(next_week_end)
    return (
        ("tana", "Täna", today, today),
        ("homme", weekday_name(tomorrow), tomorrow, tomorrow),
        ("nadala_lopp", "Käesoleva nädala ülejäänud päevad", rest_of_week_start, week_end),
        ("nadal", "Järgmine nädal", next_week_start, next_week_end),
        ("kuu", "Ülejäänud kuu", month_start, month_end),
        # The later of the two ends: an empty *Ülejäänud kuu* ends before it began.
        ("kaugemal", "Kaugemal", max(month_end, next_week_end) + timedelta(days=1), None),
    )


def upcoming_groups(
    user: Any, today: date | None = None, *, items: list[wi.WorkItem] | None = None
) -> list[UpcomingGroup]:
    """Every real deadline ahead, in the six windows :func:`upcoming_windows` cuts.

    One read of the work model, one partition. Not six queries: six windows
    assembled independently is five chances for a date to appear twice or in
    none, and the partition is the property this panel is asserted on.

    Only what the department may honestly call a deadline (`real_deadlines`): a
    WAIT's expected date and a MONITOR's review date are commitments nobody
    made, and they stay in *Vajab sekkumist*, where they read as "look at this
    again" (master specification 18.8).

    *Kaugemal* is a real list now rather than the one-line summary it was. A
    deadline in November was on no screen anywhere until November, and every
    window states the full population it holds (design handoff C §3.3).
    """
    today = today or timezone.localdate()
    # ``items`` lets a page that has already read the work model avoid reading
    # it again; omitting it reads the same model with the same authorization.
    # The department page holds one read and passes it to every panel that
    # partitions it, which is what keeps the query count a property of the page
    # rather than of how many panels happen to sit on it (`work_population_ids`
    # takes the same argument for the same reason).
    deadlines = wi.real_deadlines(items if items is not None else wi.work_items(user, today=today))
    groups = []
    for key, label, starts, ends in upcoming_windows(today):
        # Through the read model's own window selector rather than a comparison
        # written here, so the rows a window discloses, the count on its heading
        # and the `?too=tahtaeg-vahemik` register query for the same window are
        # one definition (app/matters/work_items.py).
        window = wi.work_population_items(
            deadlines, wi.WORK_DEADLINE_WINDOW, today, window=(starts, ends)
        )
        groups.append(UpcomingGroup(key=key, label=label, items=window, starts=starts, ends=ends))
    return groups


# ---------------------------------------------------------------------------
# Tehtud
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PeriodOption:
    """One choice in the period control, and the URL that selects it.

    ``query`` carries the row-kind filter across, because the two controls sit
    on one section and neither may throw the other away: a reader who narrowed
    Tehtud to opinions and then asked for the quarter meant both.
    """

    key: str
    label: str
    active: bool
    query: str


@dataclass(frozen=True)
class DigestRow:
    """One thing the department finished, in the selected period."""

    when: date
    kind: str
    kind_label: str
    text: str
    initials: str
    actor_name: str
    url: str


#: The period control, and the query parameter it lives in. In the URL like
#: every other choice in this product, so a period somebody picked survives a
#: refresh and can be pasted to a colleague.
PERIOD_PARAM = "periood"
PERIOD_START_PARAM = "alates"
PERIOD_END_PARAM = "kuni"

PERIOD_7 = "7"
PERIOD_14 = "14"
PERIOD_30 = "30"
PERIOD_QUARTER = "kvartal"
PERIOD_YEAR = "aasta"
PERIOD_CUSTOM = "vahemik"

PERIOD_LABELS: tuple[tuple[str, str], ...] = (
    (PERIOD_7, "7 päeva"),
    (PERIOD_30, "30 päeva"),
    # Thirteen rolling weeks, not a calendar quarter; the URL value stays
    # `kvartal` so saved links keep working (owner's decision 2026-10-13).
    (PERIOD_QUARTER, "Viimased 13 nädalat"),
    (PERIOD_YEAR, "Aasta"),
)

#: Every named window :func:`period_from` reads, which is more than Tehtud's own
#: control offers. The fortnight is the department-wide *Muudatused* read
#: model's (docs/adr/0159): one parser for both, so the two cannot disagree
#: about where «14 päeva» starts, and Tehtud's control is unchanged.
PERIOD_NAMES: tuple[tuple[str, str], ...] = (*PERIOD_LABELS, (PERIOD_14, "14 päeva"))

#: How many digest rows are shown before the rest go behind a disclosure.
DIGEST_PREVIEW = 6
#: The ceiling on what the disclosure opens. A period nobody bounded is still a
#: page somebody has to render.
DIGEST_LIMIT = 200

#: The row-kind filter, and the query parameter it lives in. In the URL beside
#: the period, so a reader who narrowed *Tehtud* to opinions can send that view
#: to somebody else.
#:
#: It narrows the **rows**. The summary line above them stays the whole selected
#: period, because that line answers "what did this period produce" and the
#: filter answers "show me one kind of it" — two questions, and a summary that
#: moved with the filter would leave the page unable to answer the first
#: (design handoff C §9.2, brief §15B).
KIND_PARAM = "liik"
KIND_ALL = "koik"

#: The visible choices, mapped onto the `DigestRow.kind` values the rows already
#: carry. The mapping exists so the URL can read in Estonian without renaming
#: anything stored: `kind` is the digest's own vocabulary and is not rewritten
#: to make a query string look tidy (brief §15C).
DIGEST_KINDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (KIND_ALL, "Kõik", ("sent", "win", "closed", "entry")),
    ("arvamused", "Arvamused", ("sent",)),
    ("toovoidud", "Töövõidud", ("win",)),
    ("suletud", "Suletud teemad", ("closed",)),
    ("sissekanded", "Sissekanded", ("entry",)),
)


#: The scope parameter, carried by every link the section builds so that
#: changing the period or the row kind cannot silently drop the reader into
#: another scope. Its value is `app.matters.overview.SCOPE_DEPARTMENT`; naming
#: it here rather than importing it keeps this module free of a circular import,
#: and the two are asserted equal (`tests/test_department_page.py`).
SCOPE_PARAM = "vaade"
SCOPE_DEPARTMENT = "osakond"


def _page_params(
    *,
    period_key: str,
    kind: str,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, str]:
    """The URL state of the Tehtud section, as one dictionary.

    Written once because two controls build links out of it and each has to
    preserve what the other chose. A custom range carries its two dates; a named
    period does not, so a reader leaving *Vali periood…* is not left with two
    stale parameters the page then has to decide whether to believe.
    """
    params = {SCOPE_PARAM: SCOPE_DEPARTMENT, PERIOD_PARAM: period_key}
    if period_key == PERIOD_CUSTOM and start is not None and end is not None:
        params[PERIOD_START_PARAM] = format_estonian_date(start)
        params[PERIOD_END_PARAM] = format_estonian_date(end)
    params[KIND_PARAM] = kind
    return params


def kind_from(params: Any) -> str:
    """Which row kind the URL asks for, or all of them.

    An unrecognised value means all, never nothing. A hand-edited or truncated
    URL must not render a convincing empty page that reads as "the department
    did nothing this month".
    """
    value = (params.get(KIND_PARAM) or "").strip()
    return value if value in {key for key, _, _ in DIGEST_KINDS} else KIND_ALL


#: Why a typed custom range was refused — Tehtud's and Muudatused' words, one
#: set, so the two sections of Osakond say the same thing about the same mistake.
CUSTOM_RANGE_INCOMPLETE = "Vali vahemiku algus- ja lõppkuupäev."
CUSTOM_RANGE_UNREADABLE = "Vahemiku kuupäev ei ole loetav. Kasuta kuju pp.kk.aaaa."
CUSTOM_RANGE_REVERSED = "Vahemiku algus on pärast selle lõppu."


def custom_range_refusal(start: DateReading, end: DateReading) -> str:
    """Why the two typed ends of a custom range are not a window, or ``""``."""
    if start.invalid or end.invalid:
        return CUSTOM_RANGE_UNREADABLE
    if start.value is None or end.value is None:
        return CUSTOM_RANGE_INCOMPLETE
    if start.value > end.value:
        return CUSTOM_RANGE_REVERSED
    return ""


@dataclass(frozen=True)
class Period:
    """The window Tehtud is reporting on, and how it was chosen.

    ``refused`` is set when the reader typed a custom range that could not be
    used: the window is then the default one, and ``typed_start`` /
    ``typed_end`` are what was typed, so the control can show them again with
    the reason instead of quietly refilling the boxes with the fallback's dates
    (2026-10-23 bug-bounty, B-06).
    """

    key: str
    start: date
    end: date
    refused: str = ""
    typed_start: str = ""
    typed_end: str = ""

    @property
    def is_custom(self) -> bool:
        return self.key == PERIOD_CUSTOM

    @property
    def label(self) -> str:
        return dict(PERIOD_NAMES).get(self.key, short_range(self.start, self.end))

    @property
    def bounds(self) -> str:
        """The two dates the window covers, both included: ``7.10.2026–13.10.2026``.

        Printed beside a named window so «7 päeva» is never left to the reader's
        arithmetic about whether today and the seventh day back are in it.
        """
        return f"{format_estonian_date(self.start)}–{format_estonian_date(self.end)}"


#: How many calendar days each rolling window holds, today included. `kvartal`
#: is «Viimased 13 nädalat» — 91 dates, not a calendar quarter (docs/adr/0159 §5).
ROLLING_DAYS: dict[str, int] = {
    PERIOD_7: 7,
    PERIOD_14: 14,
    PERIOD_30: 30,
    PERIOD_QUARTER: 91,
}


def last_days(today: date, days: int) -> date:
    """The first day of a window of ``days`` calendar days ending on ``today``.

    Both ends are inclusive, so «7 päeva» on Monday 13 October is 7–13 October:
    seven dates, ``today − 6 … today``. It used to be ``today − 7``, which was
    eight dates under a label that says seven. Owner's decision 2026-10-13
    (docs/adr/0159 §5). ``today`` is
    the Europe/Tallinn date, and the queries compare local dates, so the window
    turns over at Tallinn midnight and not at UTC's.
    """
    return today - timedelta(days=days - 1)


def period_from(params: Any, today: date | None = None) -> Period:
    """Which window the reader asked for, or the default fortnight-equivalent.

    An unreadable, incomplete or reversed custom range falls back to the default
    rather than to nothing: a hand-edited URL should show something honest. The
    fallback carries the reason and the two strings as typed (`Period.refused`),
    so the control redisplays the dates and says what was refused.
    """
    today = today or timezone.localdate()
    key = (params.get(PERIOD_PARAM) or PERIOD_7).strip()
    if key == PERIOD_CUSTOM:
        typed_start = (params.get(PERIOD_START_PARAM) or "").strip()
        typed_end = (params.get(PERIOD_END_PARAM) or "").strip()
        start = read_flexible_date(typed_start)
        end = read_flexible_date(typed_end)
        refused = custom_range_refusal(start, end)
        if not refused and start.value is not None and end.value is not None:
            return Period(PERIOD_CUSTOM, start.value, end.value)
        return replace(
            period_from({}, today),
            refused=refused or CUSTOM_RANGE_INCOMPLETE,
            typed_start=typed_start,
            typed_end=typed_end,
        )
    if key == PERIOD_YEAR:
        return Period(PERIOD_YEAR, date(today.year, 1, 1), today)
    if key not in ROLLING_DAYS:
        key = PERIOD_7
    return Period(key, last_days(today, ROLLING_DAYS[key]), today)


def period_options(period: Period, kind: str = KIND_ALL) -> list[PeriodOption]:
    return [
        PeriodOption(
            key=key,
            label=label,
            # None while a typed range was refused: the reader did not choose
            # the fallback, and the page should not say they did.
            active=period.key == key and not period.refused,
            query=urlencode(_page_params(period_key=key, kind=kind)),
        )
        for key, label in PERIOD_LABELS
    ]


@dataclass(frozen=True)
class KindOption:
    """One choice in the row-kind filter, and the URL that selects it.

    ``query`` carries the period across — including a custom range's two dates —
    so narrowing to opinions does not silently reset the window the reader chose.
    """

    key: str
    label: str
    active: bool
    query: str


@dataclass
class Digest:
    """What the department finished in one period.

    ``rows`` is what the kind filter left; the four counts describe the **whole**
    period whatever that filter is. Both are on the object rather than derived
    in the template, so the rule that the summary does not move is one line of
    code and one assertion rather than a convention.
    """

    period: Period
    kind: str = KIND_ALL
    rows: list[DigestRow] = field(default_factory=list)
    #: Sent opinions in the period from the one reader (`opinions.opinion_facts`,
    #: docs/adr/0214 §6) — what Seis, Aruandlus and Statistika count. The «Arvamus
    #: välja» rows below stay the `Koja arvamus` documents registered in Juristid.
    sent: int = 0
    closed: int = 0
    victories: int = 0
    entries: int = 0

    @property
    def total(self) -> int:
        return len(self.rows)

    @property
    def preview(self) -> list[DigestRow]:
        return self.rows[:DIGEST_PREVIEW]

    @property
    def rest(self) -> list[DigestRow]:
        return self.rows[DIGEST_PREVIEW:]

    @property
    def kinds(self) -> list[KindOption]:
        return [
            KindOption(
                key=key,
                label=label,
                active=key == self.kind,
                query=urlencode(
                    _page_params(
                        period_key=self.period.key,
                        kind=key,
                        start=self.period.start,
                        end=self.period.end,
                    )
                ),
            )
            for key, label, _ in DIGEST_KINDS
        ]


def _digest_url(matter_id: Any) -> str:
    return reverse("matters:matter_detail", kwargs={"pk": matter_id})


def build_digest(
    user: Any,
    period: Period,
    kind: str = KIND_ALL,
    *,
    facts: list[Any] | None = None,
    workers: Callable[[], Iterable[Any]] | None = None,
) -> Digest:
    """Four kinds of finished work, newest first, over one window.

    Read from the canonical records rather than from the audit stream: a sent
    opinion's row is a `Submission`, a closed Matter is a Matter with a closure
    date, a work victory is a confirmed `MatterWorkVictory`, and an entry is an
    `Entry`. Each carries its own visibility, and each is scoped by it.

    **«N arvamust välja» is counted by the one reader** (`opinions.opinion_facts`,
    docs/adr/0214 §6; r101, audit DATA-01/CODE-02): the same number the Seis
    strip, Aruandlus and Statistika print for the same days, and it links to the
    list of exactly those opinions. It counted the `Submission` rows below, so the
    department's own page said 0 sent this week beside a strip that said 5. The
    rows stay the opinions registered in Juristid as documents (ADR 0214 §6
    keeps that list on `Submission`), so a period can count more opinions than
    it lists rows of. ``facts`` is the page's one read of the
    sent opinions; without it they are read here.
    """
    facts = facts if facts is not None else opinions.opinion_facts(user)
    sent_count = len(opinions.sent_between(facts, period.start, period.end))
    # The three other numbers are counted **before** the rows are capped at
    # :data:`DIGEST_LIMIT` (audit r99 DATA-07): «203 teemat suletud» read 200.
    # A count query only when the capped list is full — below the cap its
    # length is the count, and the page keeps its query budget.
    sent = list(
        sent_submissions(user, since=period.start, until=period.end)
        # The owner too: a send recorded without `sent_by` names the file's
        # owner below, and reading it per row was one query per opinion.
        .select_related("matter__owner", "sent_by")
        .order_by("-sent_at")[:DIGEST_LIMIT]
    )
    closed_population = closed_matters(user, since=period.start, until=period.end)
    closed = list(
        closed_population.select_related("owner", "closed_by").order_by("-closed_at")[:DIGEST_LIMIT]
    )
    # `WorkVictoryStatus.CONFIRMED`, which is what this field stores.
    # `FactStatus.ACTIVE` stood here and belongs to a different fact's
    # vocabulary, so the filter matched nothing and the row read «0
    # töövõitu» however many the department had confirmed
    # (app/intelligence/enums.py, brief §23).
    # Real data only, like the two figures above (TQ-A-08, owner rule 4.12.2026:
    # completed-work figures are real-only, operational lists may show TEST). The
    # rows are these populations capped, so the list under each number is the
    # population it counted.
    victory_population = MatterWorkVictory.objects.visible_to(user).filter(
        local_day_range("confirmed_at", period.start, period.end),
        status=WorkVictoryStatus.CONFIRMED,
        matter__data_class=MatterDataClass.REAL,
    )
    archived = Matter.objects.onenote_archive()  # in no figure (docs/adr/0285)
    victory_population = victory_population.exclude(matter__in=archived)
    victories = list(
        victory_population.select_related("matter__owner", "confirmed_by").order_by(
            "-confirmed_at"
        )[:DIGEST_LIMIT]
    )
    entry_population = Entry.objects.visible_to(user).filter(
        local_day_range("occurred_at", period.start, period.end),
        matter__data_class=MatterDataClass.REAL,
    )
    entry_population = entry_population.exclude(matter__in=archived)
    entries = list(
        entry_population.select_related("matter", "author").order_by("-occurred_at")[:DIGEST_LIMIT]
    )

    # On Osakond, the names its people table gives (QA-04, 1.12.2026): «Marko», not
    # «Marko Udras» beside «Ireen» on the same page; a shared first name is lengthened
    # there and here.
    actors = [
        person
        for person in (
            *(s.sent_by or s.matter.owner for s in sent),
            *(v.confirmed_by or v.matter.owner for v in victories),
            *(m.closed_by or m.owner for m in closed),
            *(e.author for e in entries),
        )
        if person is not None
    ]
    # Only where the page names its colleagues by first name (Osakond passes its one read of
    # the workers); Muudatused names everybody in full in every table, Tehtud included.
    names = department_colleague_names(actors, workers=workers) if workers is not None else {}

    def person(actor: Any) -> tuple[str, str]:
        if actor is None:
            return ("··", "")
        return (actor.initials, names.get(actor.pk) or actor.display_name)

    rows: list[DigestRow] = []
    for submission in sent:
        initials, name = person(submission.sent_by or submission.matter.owner)
        rows.append(
            DigestRow(
                when=timezone.localtime(submission.sent_at).date(),
                kind="sent",
                kind_label="Arvamus välja",
                text=submission.matter.title,
                initials=initials,
                actor_name=name,
                url=_digest_url(submission.matter_id),
            )
        )
    for victory in victories:
        initials, name = person(victory.confirmed_by or victory.matter.owner)
        rows.append(
            DigestRow(
                when=timezone.localtime(victory.confirmed_at).date(),
                kind="win",
                kind_label="Töövõit",
                text=victory.title,
                initials=initials,
                actor_name=name,
                url=_digest_url(victory.matter_id),
            )
        )
    for matter in closed:
        # Whoever closed it (`close_matter` writes `closed_by`), as Viimased
        # tegevused and Muudatused say; the owner only when the closure names
        # nobody — an imported or cut-over closure — as for a send without
        # `sent_by` above (2026-10-28 audit, B-03).
        initials, name = person(matter.closed_by or matter.owner)
        rows.append(
            DigestRow(
                when=timezone.localtime(matter.closed_at).date(),
                kind="closed",
                kind_label="Teema suletud",
                text=matter.title,
                initials=initials,
                actor_name=name,
                url=_digest_url(matter.pk),
            )
        )
    for entry in entries:
        initials, name = person(entry.author)
        rows.append(
            DigestRow(
                when=timezone.localtime(entry.occurred_at).date(),
                kind="entry",
                kind_label="Sissekanne",
                text=entry.matter.title,
                initials=initials,
                actor_name=name,
                url=_digest_url(entry.matter_id),
            )
        )

    # The three outcomes first, then the entries: a period is read for what came
    # out of it, and a day's notes under a sent opinion is the order somebody
    # actually scans. Newest first inside that.
    order = {"sent": 0, "win": 0, "closed": 0, "entry": 1}
    rows.sort(key=lambda row: (order[row.kind], -row.when.toordinal()))

    wanted = {key: kinds for key, _, kinds in DIGEST_KINDS}[kind]
    return Digest(
        period=period,
        kind=kind,
        rows=[row for row in rows if row.kind in wanted],
        # Counted before the filter, and deliberately: the four numbers are the
        # period's output, not the visible list's length.
        sent=sent_count,
        closed=_uncapped(closed, closed_population),
        victories=_uncapped(victories, victory_population),
        entries=_uncapped(entries, entry_population),
    )


def _uncapped(rows: list[Any], population: QuerySet[Any]) -> int:
    """How many rows ``population`` holds, given its first :data:`DIGEST_LIMIT`.

    Below the cap the list *is* the population; at the cap it may not be, and
    the database counts it (audit r99 DATA-07).
    """
    return len(rows) if len(rows) < DIGEST_LIMIT else population.count()


# ---------------------------------------------------------------------------
# The right rail
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RailRow:
    label: str
    count: int
    url: str
    tone: str = ""


def incoming_rail(
    user: Any,
    today: date | None = None,
    *,
    items: list[Any] | None = None,
    unreviewed_count: int | None = None,
) -> list[RailRow]:
    """*Uued teemad* — what has arrived, and what has been left alone.

    Three rows the department page used to spread across two surfaces: the Seis
    strip's «uut sel nädalal», Ülevaade's *Uued teemad* rail and this module's
    own *Vajab sekkumist* rail all counted from these same three definitions
    (design handoff C §3.4).

    Nothing is redefined here. Each row is the register parameters that *are*
    its definition, counted through the register's own filter pipeline and
    linked as the same parameters, so the number and the list behind it are one
    query (`register_population`, master specification 18.9).

    The wording is the handoff's and is not negotiable: «Muutusteta 30 p», never
    «seisma jäänud» — a file nobody has touched for a month is a fact, and the
    other phrase is a judgement about the person carrying it.

    ``unreviewed_count`` is the strip's «uut läbi vaatamata», for a page that has
    already counted it (`seis_figures`): the same parameters for the same reader
    on the same day, so the page asks once (2026-10-28 audit, D-03).
    """
    today = today or timezone.localdate()
    population = Matter.objects.visible_to(user)

    def count(params: dict[str, Any]) -> int:
        # The page's one read of the work model, when it has one (AUD-009):
        # a `?too=` row here must not read it again for the same reader and day.
        return register_population(
            user, params, today=today, population=population, shared_items=items
        ).count()

    arrived = _arrived_this_week_params(today)
    unreviewed = _unreviewed_params(today)
    quiet = {**_open_full(), WORK_PARAM: wi.WORK_QUIET_30}

    return [
        RailRow("Uut sel nädalal", count(arrived), register_url(**arrived)),
        RailRow(
            "Uut läbi vaatamata",
            count(unreviewed) if unreviewed_count is None else unreviewed_count,
            register_url(**unreviewed),
            "warning",
        ),
        RailRow(f"Muutusteta {wi.QUIET_DAYS} p", count(quiet), register_url(**quiet)),
    ]


def reporting_rail(
    user: Any, today: date | None = None, *, facts: list[Any] | None = None
) -> list[RailRow]:
    """What the department has produced this calendar year.

    The calendar year, not the reporting year: this asks what was finished, and
    a 2019 file whose opinion went out in March is March's work
    (app/matters/dashboard.py makes the same distinction).

    Every row carries its year into its link. The label said 2026 and two of the
    three links opened every year there had ever been, which is a count that
    cannot be checked — and one of them counted a status this field never
    stores, so it read zero whatever the year held (brief §19, §23).

    «Saadetud arvamusi» is the same population as the team table's `ARVAMUSI
    VÄLJA · <aasta>` Kokku cell, from the same window, and that equality is
    asserted rather than assumed (`tests/test_department_page.py`). Its link
    carries ``?ainult=arvamused``, so the list it opens leaves out the «no
    comments» answers the figure leaves out (`workspace.reportable_opinions`,
    2026-10-28 audit B-04; `tests/test_sent_opinion_drill_through.py`).
    """
    today = today or timezone.localdate()
    year = today.year
    start, end = reporting_year(today)
    # **Real data only** (docs/adr/0024 «reporting must opt in»), as «Saadetud
    # arvamusi» above them and Statistika's own copy of these rows
    # (`overview_strip._scoped`): the register's default is real and TEST
    # together, so without ``andmed`` a closed TEST Teema counted here and not in
    # Tehtud's «suletud» or Statistika (TQ-A-02). The scope goes into the params,
    # so the figure and its link cannot be scoped apart.
    from app.reporting.selectors.base import REGISTER_DATA_SCOPE

    closed_params = {
        "olek": "suletud",
        "liik": RecordMode.FULL.value,
        "suletud": str(year),
        "andmed": REGISTER_DATA_SCOPE,
    }
    # `?olek=koik`: a work victory does not stop being one when the file closes,
    # and the register's default would hide most of them.
    victory_params = {VICTORY_PARAM: str(year), "olek": "koik", "andmed": REGISTER_DATA_SCOPE}
    return [
        RailRow(
            "Saadetud arvamusi",
            len(
                opinions.sent_between(
                    facts if facts is not None else opinions.opinion_facts(user), start, end
                )
            ),
            opinions.rows_url(start, end),
        ),
        RailRow(
            "Teemasid töövõiduga",
            # Counted through the register, in the register's own parameters,
            # because the register is the destination now: the standalone
            # Töövõidud page is retired and `?toovoit=<aasta>` is the narrowing
            # that reproduces it (docs/adr/0071).
            #
            # So this counts **Matters** rather than victories, and the row
            # says so. A count of rows over a list of Matters is exactly the
            # count-disagrees-with-its-list failure this page exists to avoid
            # (ADR 0043), and one file can legitimately win twice.
            #
            # The year is still the business period — not `confirmed_at`, which
            # is when somebody got round to recording it — because `?toovoit=`
            # reads `period_date`, the same column the retired page's `?aasta=`
            # read.
            register_population(user, victory_params, today=today).count(),
            register_url(**victory_params),
        ),
        RailRow(
            "Suletud teemasid",
            register_population(user, closed_params, today=today).count(),
            register_url(**closed_params),
        ),
    ]

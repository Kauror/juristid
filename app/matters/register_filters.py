"""The register's filter pipeline, as one function both the list and the KPIs use.

Why this module exists
----------------------
Every number on Ülevaade is a promise that a list exists behind it. Before this
module the promise was kept by writing the same condition twice — once as a
count on the dashboard, once as a ``?`` parameter on the register — and two
similar conditions written in two places is how a card reading *15* opens a list
of fourteen.

Here the card *is* the query string. ``summary_cards`` states its filters as the
parameters the register understands, and its count is produced by running those
parameters through :func:`apply_register_filters` — the same call
``matters:matter_list`` makes to build the page the card links to. The two
cannot disagree, because there is only one of them (master specification 18.9).

Two rules carry over unchanged from the view this was lifted out of.

**Authorization before arithmetic.** The queryset handed in has already been
through ``Matter.objects.visible_to``. Nothing here widens it: every branch adds
a condition, and the two that consult a child table (``?materjalid=``,
``?tegevus=``) scope that table to the same reader rather than reading it raw.

**An unreadable value empties the list rather than being ignored.** A filter
chip reading "31.02.2024" above the whole register is a lie the reader has no
way to catch. The one deliberate exception is ``?andmed=``, whose own default is
"no restriction".
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from django.db.models import Count, Exists, OuterRef, Q, QuerySet
from django.http import QueryDict
from django.utils import timezone

from app.core.authorization import distinct_if_fans_out
from app.core.dates import format_estonian_date, parse_flexible_date
from app.legacy_import.source_pages import MatterSourcePage
from app.matters import selectors
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.models import Matter
from app.workflow.dates import year_from

#: The register's results region. Every link that lands a reader on rows
#: rather than on the filter panel above them carries it.
#:
#: Here rather than in either page that uses it, because both did: Ülevaade
#: owned it, Osakonna töö copied it, and the merged page inherited two
#: definitions of one string (docs/adr/0049, DUP-04).
RESULTS_ANCHOR = "#tulemused"

#: The register filters that mean "open FULL", as the list understands them —
#: the base of every figure that counts current work.
OPEN_FULL: dict[str, str] = {"olek": "avatud", "liik": RecordMode.FULL.value}


def register_url(**params: Any) -> str:
    """A link into Teemad with filters already applied, landing on the rows.

    The one builder every figure that opens the register uses — Osakond,
    Ülevaade's area rows, Statistika and Minu asjad (2026-10-28 audit, A-07:
    three copies, and Minu asjad's landed on the filter panel rather than on
    the rows). Only parameters the register actually supports. Every number
    that links to a list is a promise that the list behind it holds exactly
    those rows, and the promise is kept by reusing the register's own query
    parameters rather than inventing a parallel query language (Stage-2F brief
    35). An empty value is left out rather than sent as ``?key=``.
    """
    from django.urls import reverse

    pairs = []
    for key, value in params.items():
        # A list or tuple is several values of one dimension (OR within it).
        for one in value if isinstance(value, list | tuple) else [value]:
            if one is not None and one != "":
                pairs.append(f"{key}={one}")
    query = "&".join(pairs)
    base = reverse("matters:matter_list")
    return f"{base}?{query}{RESULTS_ANCHOR}" if query else f"{base}{RESULTS_ANCHOR}"


#: What `?allikas=` means. A word rather than a boolean, because `allikas=0`
#: reads as "source number zero" in a URL somebody is editing by hand.
SOURCE_PRESENT = "on"
SOURCE_ABSENT = "puudub"
#: More than one archived page claims this Matter. A separate value rather than
#: a count parameter because it is the only threshold any statistic asks about,
#: and 402 Matters in the real corpus have it (Stage-2D brief 12).
SOURCE_SEVERAL = "mitu"

#: What `?arvamus=` selects: is an opinion being written on the file, or has one
#: gone out — from the canonical Submissions and the register's VÄLJA column
#: together (:func:`opinion_state_q`, ENG-019).
#:
#: `koostamisel` is the condition behind Osakond's *Arvamus koostamisel*
#: column, and it lives here rather than in the dashboard so the column's count
#: and the list it opens are one query. The lifecycle half of the question —
#: open, FULL, visible — is asked by the ordinary parameters beside it.
OPINION_DRAFTING = "koostamisel"
OPINION_SENT = "saadetud"
#: Every `?arvamus=` word; anything else is unreadable and empties the list.
OPINION_STATES = (OPINION_DRAFTING, OPINION_SENT)

#: What `?too=` selects: a named population of the shared dated-work read model
#: (:mod:`app.matters.work_items`), as Matters.
#:
#: It exists because four Ülevaade figures count *work* rather than open
#: actions. "12 üle tähtaja" includes an ``Oluline tähtaeg`` whose day has
#: passed, and an important deadline is not a NextAction — so `?tegevus=` could
#: never express it, and the link opened a list shorter than the number above
#: it. A list shorter than its own count reads as a bug in the count.
#:
#: Nothing new is measured here. The values are the read model's own
#: populations, resolved by the read model's own function, so the figure and the
#: list are one selector called twice (master specification 18.9).
WORK_PARAM = "too"

#: Narrows `?too=` to the work one person is responsible for, which is a
#: different question from who owns the Matter — and deliberately so: a
#: NextAction belongs to whoever must do it, an ``Oluline tähtaeg`` to the
#: Matter's owner, and Ülevaade prints the two side by side rather than summing
#: them (master specification 18.1). `?vastutaja=` answers the ownership half;
#: this answers the responsibility half.
WORK_RESPONSIBLE_PARAM = "too_vastutaja"

#: The window `?too=tahtaeg-vahemik` reads, both ends inclusive. Companions to
#: `?too=` exactly as `?too_vastutaja=` is: they narrow it and do nothing on
#: their own. Separate from `?tahtaeg_alates=`, which filters a Matter's own
#: `Arvamuse tähtaeg` column — a different fact from the dated work model, and
#: conflating them would give the same words two meanings in one URL
#: (app/matters/work_items.py).
WORK_WINDOW_START_PARAM = "too_alates"
WORK_WINDOW_END_PARAM = "too_kuni"

#: The year a Matter was closed in. Its own parameter rather than `?aasta=`,
#: which is the *reporting* year — the year the file belongs to, not the year
#: the department finished it (Ülevaade's Aruandlus rail asks the second).
CLOSED_YEAR_PARAM = "suletud"

#: What `?toovoit=` and `?joustumine=` mean. The register's own two words for
#: "this fact is on the file" and "it is not", so a reader who already knows
#: `?allikas=on` does not have to learn a second vocabulary.
FACT_PRESENT = "on"
FACT_ABSENT = "puudub"

#: Teemad answers "which files carry a Töövõit", and answers it about the same
#: population the retired Töövõidud page listed.
#:
#: The definition is imported rather than restated — `VISIBLE_VICTORY_STATUS` is
#: the one place that says which internal state is a work victory a reader may
#: see, and a register that decided this for itself would be a second definition
#: to keep in step (app/intelligence/selectors.py, docs/adr/0071).
#:
#: `?toovoit=` takes three shapes and no more: `on`, `puudub`, or a year. The
#: year is the business period the victory was recorded for — never
#: `created_at`, never `confirmed_at` — which is the same column the retired
#: page's `?aasta=` read, so a bookmark's meaning survives the move.
VICTORY_PARAM = "toovoit"

#: Teemad answers "which files carry a Jõustumine" from the structured
#: `MatterEffectiveDate` records and from nothing else: never from the title,
#: the Menetlusliik, the Hetkeseis or a tag, all of which would be guesses
#: dressed as a filter.
COMMENCEMENT_PARAM = "joustumine"

#: How each `?arvamus=` value reads in a chip and in the control.
OPINION_LABELS = {
    OPINION_DRAFTING: "Koostamisel",
    OPINION_SENT: "Saadetud",
}

#: How each `?toovoit=` value reads in the control and in a chip. A year is not
#: in here: it is offered as its own option list, and read back as itself.
VICTORY_LABELS = {
    FACT_PRESENT: "Töövõiduga",
    FACT_ABSENT: "Ilma töövõiduta",
}

#: The same for `?joustumine=`. Two words rather than a checkbox, because the
#: absence is a question people genuinely ask of this register — «millised aktid
#: ei ole veel jõustumas».
COMMENCEMENT_LABELS = {
    FACT_PRESENT: "Jõustumisega",
    FACT_ABSENT: "Ilma jõustumiseta",
}

#: The commencement window, both ends inclusive, over the same records.
#:
#: **Containment, not overlap**, and that is the whole of the period question.
#: A commencement recorded as *III kvartal 2026* is a claim about a quarter, so
#: the only window this product can honestly say it falls inside is one that
#: contains the whole quarter. Asked for 01.07–31.08 it is excluded, because it
#: may well commence in September and answering "yes" would state a precision
#: nobody recorded.
#:
#: The rule is not new here. `app.intelligence.selectors._direction_q` already
#: decides *möödunud* by `period_end` for exactly this reason — II poolaasta
#: 2027 has not passed on 2 July 2027 — and this is that rule with both ends
#: named instead of one.
#:
#: `GENERAL_ORDER` and `UNKNOWN` carry no date at all, by database constraint,
#: so neither bound can ever match one. They are found by `?joustumine=on`,
#: which is the honest place for a commencement whose date nobody knows.
COMMENCEMENT_START_PARAM = "joustub_alates"
COMMENCEMENT_END_PARAM = "joustub_kuni"

#: The two organisation directions, as URL parameters. Never merged: the same
#: register column meant the sender until 2019 and the addressee from 2020.
#: URL parameter -> the lookup path that answers it, and whether the path
#: crosses a many-to-many join. The sender side does, so its filters need an
#: explicit `.distinct()`: a Matter sent by two bodies would otherwise come back
#: twice from `?saatja=`, and — more quietly — the `visible_to` scope only adds
#: `.distinct()` when the reader is actually restricted, so a department head
#: would see the duplicate row nobody else did (Agent-E brief 39, 43).
ORGANISATION_FILTERS = {
    "saatja": ("source_organisations", True),
    "adressaat": ("addressee_organisation", False),
}

#: Dimensions a reader may choose several values of (owner's brief of
#: 2026-11-02). Values of one dimension are alternatives — OR — and different
#: dimensions narrow each other — AND. Each repeats its parameter in the
#: address (``?hetkeseis=a&hetkeseis=b``), so a single-valued link written
#: before still means what it meant. `puudub` is one of the values, never «all»:
#: ``?vastutaja=puudub&vastutaja=<id>`` is «nobody, or this person».
#: ``paritolu`` keeps its older comma form and is not listed here.
LEGAL_INSTRUMENT_PARAM = "oigusakt"
MULTI_VALUE_PARAMS: tuple[str, ...] = (
    "vastutaja",
    "hetkeseis",
    "menetlusliik",
    "valdkond",
    "silt",
    "liik",
    "arvamus",
    LEGAL_INSTRUMENT_PARAM,
)

#: Windows over a child record rather than a Matter column, each read as this
#: reader may see that record. Both ends inclusive, Tallinn days.
SENT_START_PARAM = "saadetud_alates"
SENT_END_PARAM = "saadetud_kuni"
STEP_START_PARAM = "samm_alates"
STEP_END_PARAM = "samm_kuni"
ACTIVITY_START_PARAM = "viimane_alates"
ACTIVITY_END_PARAM = "viimane_kuni"
CHILD_WINDOWS: tuple[tuple[str, str], ...] = (
    (SENT_START_PARAM, SENT_END_PARAM),
    (STEP_START_PARAM, STEP_END_PARAM),
    (ACTIVITY_START_PARAM, ACTIVITY_END_PARAM),
)

#: Said under the date boxes when a window ends before it begins. The register
#: is emptied rather than the two ends swapped: a guess is a different question.
RANGE_ERROR = "Vahemiku algus on hilisem kui lõpp."


#: The sentence for a date the filter could not read (FUNB-11). An unreadable
#: date empties the list, as it always has; what changed is that the page now
#: says why, like `RANGE_ERROR` does, instead of «Selle filtriga teemasid ei
#: leitud», which reads as an answer about the work.
UNREADABLE_DATE_KEY = "kuupaev_viga"


def unreadable_date_error(raw: str) -> str:
    """«„3.2026” ei ole kuupäev. Kirjuta kuupäev kujul 7.9.2026.»

    A well-formed day that does not exist says why once (QA-03 / F-05):
    «„31.02.2026” — Sellist kuupäeva ei ole: veebruaris on 28 päeva.», not
    «ei ole kuupäev» followed by «Sellist kuupäeva ei ole».
    """
    from app.core.dates import ESTONIAN_DATE_ERROR, impossible_date_message

    reason = impossible_date_message(raw)
    if reason:
        return f"„{raw}” — {reason}"
    return f"„{raw}” ei ole kuupäev. {ESTONIAN_DATE_ERROR}"


def values_of(params: Any, name: str) -> list[str]:
    """Every value of one parameter, in the order given, without blanks or repeats.

    ``QueryDict.get`` returns the *last* value only, and ``dict(params)`` or
    ``params.items()`` do the same — the trap that would quietly turn
    «Ettevalmistus või Kooskõlastus» into «Kooskõlastus». A plain mapping may
    hold a string or a list.
    """
    if hasattr(params, "getlist"):
        raw: list[Any] = list(params.getlist(name))
    else:
        value = params.get(name) if hasattr(params, "get") else None
        raw = list(value) if isinstance(value, list | tuple) else [value]
    chosen: list[str] = []
    for value in raw:
        text = "" if value is None else str(value).strip()
        if text and text not in chosen:
            chosen.append(text)
    return chosen


#: Which parameters hold a date, and which column each pair narrows. Both ends
#: of each pair are inclusive — see `selectors.date_range_q`.
DATE_FILTERS = {
    "saabus_alates": ("received_date", "start"),
    "saabus_kuni": ("received_date", "end"),
    "tahtaeg_alates": ("response_deadline", "start"),
    "tahtaeg_kuni": ("response_deadline", "end"),
    # When the record was opened here, as distinct from when the material
    # arrived. Saabunud counts «loodud sel nädalal» and «loodud sel kuul», and a
    # figure with no list behind it is a figure this product does not print — so
    # the pair exists to give those two numbers the population they name
    # (01-EHITUSJUHIS §3.3). `created_at` is a timestamp, so it is compared on
    # the local date, exactly as `sent_at` is on the department digest.
    "loodud_alates": ("created_at__date", "start"),
    "loodud_kuni": ("created_at__date", "end"),
    # The last time the record itself was saved — any field, by anybody or by
    # the importer. Deliberately not «viimane tegevus» (`viimane_*`), which is
    # the last piece of *work* (app/matters/activity.py): a typo fixed in a
    # title is a modification and is not activity.
    "muudetud_alates": ("updated_at__date", "start"),
    "muudetud_kuni": ("updated_at__date", "end"),
}


#: The dash characters a person actually types into a year range.
#:
#: `Aasta` is a free-text box, and the range separator in it is whatever the
#: keyboard, the word processor or the clipboard produced. Word substitutes an
#: en dash for a hyphen between digits as you type, and a range pasted out of a
#: document therefore arrives as `2020–2026` — which parsed as nothing, emptied
#: the register, and was reported as «Selle filtriga teemasid ei leitud»: a
#: filter that never ran, presented as an answer about the work
#: (adversarial QA 2026-09-12, QA-07).
#:
#: Normalising is the whole fix. All three mean one range, because in the only
#: place this value is read there is nothing else they could mean.
YEAR_RANGE_DASHES = "\u2013\u2014\u2212"

#: What went wrong, and then what the box accepts.
#:
#: Both halves, in that order. A sentence that only lists the accepted formats
#: reads as ordinary help text under a box — which is exactly the ambiguity this
#: finding is about, since the register below it is empty either way. It has to
#: say that the value was not understood first (QA-07).
YEAR_FILTER_ERROR = "Aastat ei saanud lugeda. Kirjuta 2026, vahemik 2020-2026 või „teadmata“."


def read_reporting_year(value: str) -> tuple[int, int] | None:
    """`?aasta=` as a closed span of years, or ``None`` if it cannot be read.

    The one reader, so the filter and the message about the filter cannot
    disagree about what «unreadable» means.
    """
    cleaned = (value or "").strip()
    for dash in YEAR_RANGE_DASHES:
        cleaned = cleaned.replace(dash, "-")
    parts = [part.strip() for part in cleaned.split("-")]
    try:
        if len(parts) == 1:
            first = last = int(parts[0])
        elif len(parts) == 2:
            first, last = int(parts[0]), int(parts[1])
        else:
            return None
    except ValueError:
        return None
    if first > last:
        return None
    return first, last


def filter_by_reporting_year(queryset: Any, value: str) -> Any:
    """Apply `?aasta=`, using the same condition the year chart counted with.

    Accepts `YYYY`, `YYYY-YYYY` — with any of the dashes a keyboard or a word
    processor produces — or the word that asks for the bucket with no usable
    year. An unreadable value empties the list rather than being ignored: a
    filter chip saying "2O24" above the whole register would be a lie the reader
    has no way to catch.

    Emptying is not on its own enough, though, and that was QA-07: the caller
    now also asks :func:`read_reporting_year` whether the value was readable, so
    an empty list produced by a filter that never ran is reported as a filter
    that never ran rather than as «no Teemad match this».
    """
    if value == selectors.UNKNOWN_YEAR:
        return queryset.filter(selectors.unknown_register_year_q())

    span = read_reporting_year(value)
    if span is None:
        return queryset.none()
    first, last = span
    return queryset.filter(selectors.register_year_q(start=first, end=last))


def apply_date_filters(queryset: Any, params: Any) -> tuple[Any, dict[str, str]]:
    """``?saabus_alates=`` and its three siblings, as two closed intervals.

    An unreadable date empties the list rather than being ignored, for the same
    reason an unreadable year does: a chip reading "31.02.2024" above the whole
    register is a lie the reader has no way to catch.

    The parameter is read the way an Estonian writes a date — `7.9.2026` — and
    ISO is still accepted, because every link, bookmark and saved query written
    before the date system was made Estonian carries ISO and must keep working
    (app/core/dates.py).

    The echo is what the control redisplays, and it is the *parsed* date
    rendered Estonian rather than the raw string. A URL carrying ISO therefore
    shows `7.9.2026` in the box above the results, which is the point: one date
    format reaches the reader regardless of what reached the server.
    """
    from app.core.dates import format_estonian_date, parse_flexible_date

    bounds: dict[str, dict[str, Any]] = {}
    echo: dict[str, str] = {}
    for parameter, (field, edge) in DATE_FILTERS.items():
        raw = (params.get(parameter) or "").strip()
        if not raw:
            continue
        parsed = parse_flexible_date(raw)
        if parsed is None:
            # The raw text is echoed back so the reader can see what was
            # refused, rather than an empty box above an empty register.
            echo[parameter] = raw
            echo[UNREADABLE_DATE_KEY] = unreadable_date_error(raw)
            return queryset.none(), echo
        echo[parameter] = format_estonian_date(parsed)
        bounds.setdefault(field, {})[edge] = parsed

    for field, edges in bounds.items():
        if edges.get("start") and edges.get("end") and edges["start"] > edges["end"]:
            echo["vahemik_viga"] = RANGE_ERROR
            return queryset.none(), echo
        queryset = queryset.filter(
            selectors.date_range_q(field, start=edges.get("start"), end=edges.get("end"))
        )
    return queryset, echo


def _window(params: Any, start_name: str, end_name: str) -> tuple[Any, Any, dict[str, str], bool]:
    """Read one child-record window: (start, end, echo, readable)."""
    from app.core.dates import format_estonian_date, parse_flexible_date

    edges: dict[str, Any] = {}
    echo: dict[str, str] = {}
    readable = True
    for name in (start_name, end_name):
        given = values_of(params, name)
        if len(given) > 1:
            # Two different start dates is a question with no one answer.
            echo[name] = " / ".join(given)
            readable = False
            continue
        raw = given[0] if given else ""
        if not raw:
            continue
        parsed = parse_flexible_date(raw)
        if parsed is None:
            echo[name] = raw
            echo.setdefault(UNREADABLE_DATE_KEY, unreadable_date_error(raw))
            readable = False
        else:
            echo[name] = format_estonian_date(parsed)
            edges[name] = parsed
    start, end = edges.get(start_name), edges.get(end_name)
    if start and end and start > end:
        echo["vahemik_viga"] = RANGE_ERROR
        readable = False
    return start, end, echo, readable


def sending_days_without_a_document() -> tuple[tuple[QuerySet[Any], str], ...]:
    """The records that hold a sending day but no sent document, each with its day's field.

    What «Arvamus saadetud» prints beside the sent opinions themselves: Lovable's
    current sending, the current register row's VÄLJA date, and a request answered in
    writing without a document (docs/adr/0214 §2-3). The column and the
    ``saadetud_*`` window both read this list, so a day the table prints is a day the
    window finds (docs/adr/0200 §3).
    """
    from app.legacy_import.current_state import CurrentRegisterState, RegisterCurrency
    from app.legacy_import.lovable_sync_models import LovableOpinionOutcome, OpinionOutcome
    from app.matters.enums import ResponseAnswerKind, ResponseDeadlineOutcome
    from app.matters.models import MatterResponseDeadline

    return (
        (
            LovableOpinionOutcome.objects.filter(
                superseded_by__isnull=True,
                outcome=OpinionOutcome.SENT,
                sent_on__isnull=False,
            ),
            "sent_on",
        ),
        (
            CurrentRegisterState.objects.filter(
                currency=RegisterCurrency.CURRENT, opinion_sent_date__isnull=False
            ),
            "opinion_sent_date",
        ),
        (
            MatterResponseDeadline.objects.filter(
                outcome=ResponseDeadlineOutcome.ANSWERED,
                submission__isnull=True,
                answer_kind=ResponseAnswerKind.WRITTEN,
                answered_on__isnull=False,
            ),
            "answered_on",
        ),
    )


def apply_child_windows(
    queryset: QuerySet[Matter], user: Any, params: Any
) -> tuple[QuerySet[Matter], dict[str, str]]:
    """The three windows over child records, each scoped to this reader first.

    * ``saadetud_*`` — a sending day of the Matter's lies in the window. The days
      are the ones the «Arvamus saadetud» column reads: a `Submission` that was
      `historically_sent()` (sent, including one later withdrawn or superseded;
      never a draft), read through ``visible_to`` so a restricted send cannot
      surface its Matter, and `sending_days_without_a_document`. The column prints
      the latest of them; the window finds any of them (docs/adr/0200 §3).
    * ``samm_*`` — the open next step's date (`NextAction.target_date`) in the
      window. By the one window rule (`workflow.dates.period_in_window`, ADR
      0122 §2) a window bounded in days never holds «oktoober 2026»: only a
      day-precise date can fall inside it.
    * ``viimane_*`` — the last substantive activity, the very fact the
      «Viimane tegevus» column names (`activity.last_activity_within`): a day
      inside the window, or a period (month, quarter, half-year, year) that
      lies **wholly** inside it — never its anchor read as a day. A Matter
      whose only date is the native-record ``updated_at`` fallback has no
      substantive activity and is in no window; the modification stamp is
      ``muudetud_*``.

    An unreadable date or an inverted range empties the register and says so —
    it never widens it.
    """
    from app.matters.activity import annotate_last_activity, last_activity_within
    from app.submissions.models import Submission
    from app.workflow.enums import ActionStatus, DatePrecision
    from app.workflow.models import NextAction

    echo: dict[str, str] = {}
    start, end, part, readable = _window(params, SENT_START_PARAM, SENT_END_PARAM)
    echo |= part
    if not readable:
        return queryset.none(), echo
    if start or end:
        sends = Submission.objects.visible_to(user).historically_sent()
        if start:
            sends = sends.filter(sent_at__date__gte=start)
        if end:
            sends = sends.filter(sent_at__date__lte=end)
        in_window = Q(Exists(sends.filter(matter=OuterRef("pk"))))
        for rows, day in sending_days_without_a_document():
            if start:
                rows = rows.filter(**{f"{day}__gte": start})
            if end:
                rows = rows.filter(**{f"{day}__lte": end})
            in_window |= Q(Exists(rows.filter(matter=OuterRef("pk"))))
        queryset = queryset.filter(in_window)

    start, end, part, readable = _window(params, STEP_START_PARAM, STEP_END_PARAM)
    echo |= part
    if not readable:
        return queryset.none(), echo
    if start or end:
        steps = NextAction.objects.visible_to(user).filter(
            status=ActionStatus.OPEN,
            target_date__isnull=False,
            date_precision__in=(DatePrecision.EXACT, DatePrecision.INFERRED),
        )
        if start:
            steps = steps.filter(target_date__gte=start)
        if end:
            steps = steps.filter(target_date__lte=end)
        queryset = queryset.filter(Exists(steps.filter(matter=OuterRef("pk"))))

    start, end, part, readable = _window(params, ACTIVITY_START_PARAM, ACTIVITY_END_PARAM)
    echo |= part
    if not readable:
        return queryset.none(), echo
    if start or end:
        if "activity_entry_at" not in queryset.query.annotations:
            queryset = annotate_last_activity(queryset, user)
        queryset = last_activity_within(queryset, start, end)
    return queryset, echo


def opinion_outcome_recorded_q(user: Any) -> Q:
    """Has this Matter's opinion process reached an outcome, as this reader may see it.

    Juristid's records of what Lovable keeps in ``valja`` / ``valja_kuupaev``
    (docs/adr/0149, amendment of 2026-11-11): an opinion went out, or Koda
    decided not to send one. Any one of three facts is an outcome:

    * a SENT :class:`~app.submissions.models.Submission` this reader may see —
      Koda's opinion as a record;
    * a CURRENT register row whose ``VÄLJA`` holds anything — read for
      presence, as ADR 0021 decided for the Excel-era register, whose unreadable
      marks are not unsent opinions;
    * an ended ``Arvamuse tähtaeg`` whose outcome is ``ANSWERED`` (answered,
      with or without a document here) or ``NOT_ANSWERING`` («ei saatnud»).

    A passed deadline is not an outcome, and neither is a moved, replaced,
    cancelled or closed request: nothing in them says an opinion went out or
    was declined. The Submission half is scoped to the reader, so a hidden send
    decides nothing for somebody who may not see it (AUTH-003).
    """
    from app.legacy_import.current_state import CurrentRegisterState
    from app.legacy_import.lovable_sync_models import OpinionOutcome
    from app.matters.enums import ResponseDeadlineOutcome
    from app.matters.models import MatterResponseDeadline
    from app.submissions.models import Submission

    sent = Submission.objects.visible_to(user).filter(matter=OuterRef("pk")).sent()
    register = CurrentRegisterState.objects.filter(matter=OuterRef("pk")).current()
    register = register.filter(opinion_sent_recorded=True)
    concluded = MatterResponseDeadline.objects.filter(
        matter=OuterRef("pk"),
        outcome__in=(ResponseDeadlineOutcome.ANSWERED, ResponseDeadlineOutcome.NOT_ANSWERING),
    )
    # A CLEARED Lovable statement withdraws the outcome the synchronisation
    # recorded, and with it the request it ended on that statement's word
    # (docs/adr/0213 §10, review P3-3): the ended request is no outcome then.
    return (
        Q(Exists(sent))
        | Q(Exists(register))
        | (Q(Exists(concluded)) & ~lovable_outcome_q(OpinionOutcome.CLEARED))
        | lovable_outcome_q(OpinionOutcome.SENT, OpinionOutcome.NOT_SENT)
    )


def lovable_outcome_q(*outcomes: str) -> Q:
    """Is Lovable's CURRENT statement of this Matter's opinion one of ``outcomes``.

    The synchronisation records ``valja`` / ``valja_kuupaev`` as
    :class:`~app.legacy_import.lovable_sync_models.LovableOpinionOutcome` rows
    (docs/adr/0213 §10): the current row is the one no later row supersedes.
    Lovable is the authoritative source for this field, so its SENT or
    NOT_SENT ends «koostamisel» whatever else Juristid holds; a CLEARED row
    states nothing.
    """
    from app.legacy_import.lovable_sync_models import LovableOpinionOutcome

    current = LovableOpinionOutcome.objects.filter(
        matter=OuterRef("pk"), superseded_by__isnull=True, outcome__in=outcomes
    )
    return Q(Exists(current))


def opinion_state_q(user: Any, value: str) -> Q:
    """The one definition of «Arvamus koostamisel» and «Arvamus saadetud», per Matter.

    Osakond's ARVAMUS KOOSTAMISEL column and strip figure, Minu asjad's opinion
    figures and the register's ``?arvamus=`` all read this, so a figure and the
    list behind it are one query.

    **koostamisel follows Lovable's «Arvamusi koostamisel»** (docs/adr/0149,
    amendment of 2026-11-11). Lovable counts a topic whose ``valja_kuupaev`` is
    empty and whose ``valja`` is not «ei saatnud» — the opinion *outcome*, never
    whether a «Koostan arvamust» step exists. In Juristid's records that is
    either

    * a current ``Arvamuse tähtaeg`` still owed — the response obligation as
      :func:`app.matters.work_items.response_obligation_outstanding_q` reads it,
      so a later request after an earlier opinion is drafting again, and a
      passed deadline is still owed; or
    * no current deadline and no outcome at all
      (:func:`opinion_outcome_recorded_q`): Lovable's blank ``valja`` on a topic
      with no deadline is «koostamisel» too.

    A DRAFT Submission or an open opinion step changes neither: they are work in
    progress, not an outcome, and Lovable counts the same topic without them.

    Lovable's own current outcome (:func:`lovable_outcome_q`) decides first:
    SENT or NOT_SENT is never «koostamisel».

    **saadetud** — a SENT Submission this reader may see, **or** a CURRENT
    register row whose VÄLJA is a date (``recorded_sent``), **or** Lovable's
    current SENT outcome; never «ei saatnud» (RULE-04).

    The lifecycle half — open, FULL, visible — is the caller's, asked by the
    register's ordinary parameters or by ``dashboard.active_matters``. Both
    halves here are correlated ``EXISTS`` subqueries, so a Matter is one row.
    An unknown ``value`` matches nothing.
    """
    from app.legacy_import.current_state import CurrentRegisterState
    from app.legacy_import.lovable_sync_models import OpinionOutcome
    from app.matters.work_items import response_obligation_outstanding_q
    from app.submissions.models import Submission

    if value not in {OPINION_DRAFTING, OPINION_SENT}:
        return Q(pk__in=[])

    if value == OPINION_SENT:
        readable = Submission.objects.visible_to(user).filter(matter=OuterRef("pk"))
        register = CurrentRegisterState.objects.filter(matter=OuterRef("pk"))
        return (
            Q(Exists(readable.sent()))
            | Q(Exists(register.recorded_sent()))
            | lovable_outcome_q(OpinionOutcome.SENT)
        )
    return ~lovable_outcome_q(OpinionOutcome.SENT, OpinionOutcome.NOT_SENT) & (
        response_obligation_outstanding_q(user)
        | (Q(response_deadline__isnull=True) & ~opinion_outcome_recorded_q(user))
    )


def filter_by_opinion_state(queryset: QuerySet[Matter], user: Any, value: str) -> QuerySet[Matter]:
    """Apply `?arvamus=`: is an opinion being written here, or has one gone out.

    The condition is :func:`opinion_state_q`, which Osakond's column reaches
    through ``dashboard.drafting_matters`` — so the figure, the link under it and
    this filter are one definition rather than three similar ones.
    """
    return queryset.filter(opinion_state_q(user, value))


def filter_by_work_victory(queryset: QuerySet[Matter], user: Any, value: str) -> QuerySet[Matter]:
    """Apply `?toovoit=`: does this file carry a work victory a reader may see.

    **Authorization happens before the existence test contributes anything.**
    The subquery is ``MatterWorkVictory.objects.visible_to(user)`` rather than
    the raw table, so a victory restricted below its Matter cannot make that
    Matter appear — or, under `puudub`, make it disappear. A row this reader may
    not read is a row that does not exist for this reader, in both directions
    (Stage-2G brief 31, docs/adr/0071).

    **A Matter appears once however many victories it carries.** ``Exists`` is a
    correlated subquery rather than a join, so the register's row count is
    unchanged by a file that won three times — the failure a naive
    ``filter(work_victories__status=...)`` would produce, and the one the
    sender-side filters above already pay ``.distinct()`` to avoid.

    An unreadable value empties the list rather than being ignored, like every
    other filter in this module.
    """
    from app.intelligence.models import MatterWorkVictory
    from app.intelligence.selectors import VISIBLE_VICTORY_STATUS

    victories = MatterWorkVictory.objects.visible_to(user).filter(
        status=VISIBLE_VICTORY_STATUS, matter=OuterRef("pk")
    )
    if value in {FACT_PRESENT, FACT_ABSENT}:
        return queryset.annotate(has_victory=Exists(victories)).filter(
            has_victory=value == FACT_PRESENT
        )

    # A year, read through the same reader every other `?aasta=` uses, so a
    # value outside the supported range empties the list here too rather than
    # reaching `period_date__year` and raising (CORR-02).
    year = year_from(value)
    if year is None:
        return queryset.none()
    # A victory with no period stays out of every year. It is never inferred
    # into the selected one (Stage-2G brief 27).
    dated = victories.filter(period_date__year=year)
    return queryset.annotate(has_dated_victory=Exists(dated)).filter(has_dated_victory=True)


def commencement_window(
    params: Any,
) -> tuple[tuple[date | None, date | None] | None, dict[str, str]]:
    """``?joustub_alates=``/``?joustub_kuni=`` as a closed interval, and its echo.

    ``None`` for the interval means "no window was asked for". A window whose
    text does not parse comes back as ``(None, None)`` *with* an echo, which the
    caller reads as "this emptied the list" — the same contract
    :func:`apply_date_filters` keeps, and for the same reason: a chip reading
    "31.02.2024" above the whole register is a lie the reader has no way to
    catch.

    Read the way an Estonian writes a date, with ISO still accepted, and echoed
    back in the one form this application writes (app/core/dates.py).
    """
    echo: dict[str, str] = {}
    bounds: dict[str, date | None] = {}
    asked = False
    for parameter, edge in (
        (COMMENCEMENT_START_PARAM, "start"),
        (COMMENCEMENT_END_PARAM, "end"),
    ):
        raw = (params.get(parameter) or "").strip()
        if not raw:
            continue
        asked = True
        parsed = parse_flexible_date(raw)
        if parsed is None:
            # The raw text, so the reader can see what was refused.
            echo[parameter] = raw
            echo[UNREADABLE_DATE_KEY] = unreadable_date_error(raw)
            return (None, None), echo
        echo[parameter] = format_estonian_date(parsed)
        bounds[edge] = parsed
    if not asked:
        return None, echo
    start, end = bounds.get("start"), bounds.get("end")
    if start and end and start > end:
        # The same answer the other ranges give (`_window`): empty, and why.
        echo["vahemik_viga"] = RANGE_ERROR
        return (None, None), echo
    return (start, end), echo


def filter_by_commencement(
    queryset: QuerySet[Matter],
    user: Any,
    value: str,
    window: tuple[date | None, date | None] | None = None,
) -> QuerySet[Matter]:
    """Apply `?joustumine=` and the commencement window, over one child read.

    The population is the Matter's **active** ``MatterEffectiveDate`` records,
    scoped to this reader first — same rule and same reason as
    :func:`filter_by_work_victory`, and it matters more here because a
    commencement is frequently the most sensitive thing on a restricted file.

    The window narrows that same population by containment; see
    :data:`COMMENCEMENT_START_PARAM` for why containment and not overlap. Both
    ends are optional and both are inclusive.

    ``?joustumine=puudub`` and a window together are a contradiction — "carries
    no commencement, and it is in April" — and produce nothing, which is what
    the two conditions honestly mean read together rather than a special case.
    """
    from app.intelligence.enums import FactStatus
    from app.intelligence.models import MatterEffectiveDate

    if value and value not in {FACT_PRESENT, FACT_ABSENT}:
        return queryset.none()

    commencements = MatterEffectiveDate.objects.visible_to(user).filter(
        status=FactStatus.ACTIVE, matter=OuterRef("pk")
    )

    if value:
        queryset = queryset.annotate(has_commencement=Exists(commencements)).filter(
            has_commencement=value == FACT_PRESENT
        )

    if window is not None:
        start, end = window
        if start is None and end is None:
            # A window was asked for and could not be read.
            return queryset.none()
        dated = commencements.filter(commencement_window_q(start, end))
        queryset = queryset.annotate(commences_in_window=Exists(dated)).filter(
            commences_in_window=True
        )
    return queryset


def commencement_window_q(start: date | None, end: date | None) -> Q:
    """The containment rule, as a condition on ``MatterEffectiveDate`` rows.

    One statement of it, read twice: by :func:`filter_by_commencement`, which
    asks whether a Matter has *any* commencement inside the window, and by the
    register's commencement presentation (`app.intelligence.commencements`,
    docs/adr/0158), which lists *which* ones are — so the rows under a window
    can never be a different set from the one that selected their Matters.

    The period begins no earlier than the lower bound and ends no later than
    the upper one, which is what excludes a quarter that merely overlaps the
    window. An undated row has neither, so it matches no bound.
    """
    condition = Q()
    if start is not None:
        condition &= Q(date_value__gte=start)
    if end is not None:
        condition &= Q(period_end__lte=end)
    return condition


def filter_by_work_state(
    queryset: QuerySet[Matter],
    user: Any,
    value: str,
    responsible_raw: str = "",
    today: date | None = None,
    window_start_raw: str = "",
    window_end_raw: str = "",
    shared_items: list[Any] | None = None,
) -> QuerySet[Matter]:
    """Apply `?too=`, through the read model Ülevaade counted with.

    The population is resolved by :func:`app.matters.work_items.work_population_ids`
    and nothing is re-derived here — which is what makes "Ülevaade says 12" and
    "the register lists 12" the same statement rather than two similar ones.

    An unrecognised value empties the list rather than being ignored, for the
    reason every other filter in this module does: a chip above the whole
    register is a lie the reader has no way to catch.

    ``shared_items`` is the **unnarrowed** ``work_items(user, today=today)`` for
    this same reader and this same day, offered by a page that has already read
    it. It is deliberately not called ``items``: the local ``items`` below is
    the list *after* ``?too_vastutaja=`` narrowing, and the two must never be
    confused — passing the shared list where the narrowed one belongs would
    return every colleague's work under one person's name. When narrowing
    applies the shared list is only the *source* it is filtered from; when it
    does not, it is passed straight through. Omitting it reads the same model
    with the same authorization, so every other caller is unaffected.
    """
    from app.matters import work_items as wi

    if value not in wi.WORK_POPULATION_LABELS:
        return queryset.none()

    items: list[Any] | None = None
    responsible: Any = wi.ANY_PERSON
    if responsible_raw:
        responsible = None
        if responsible_raw != selectors.MISSING:
            try:
                responsible = uuid.UUID(responsible_raw)
            except ValueError:
                return queryset.none()
        source = shared_items if shared_items is not None else wi.work_items(user, today=today)
        items = [
            item
            for item in source
            if (item.responsible.pk if item.responsible is not None else None) == responsible
        ]
    # An unreadable window empties the list rather than being ignored, for the
    # same reason an unreadable date does anywhere else in this module: a chip
    # above the whole register is a lie the reader has no way to catch.
    window: tuple[date, date | None] | None = None
    if window_start_raw or window_end_raw:
        start = parse_flexible_date(window_start_raw) if window_start_raw else today
        end = parse_flexible_date(window_end_raw) if window_end_raw else None
        if start is None or (window_end_raw and end is None):
            return queryset.none()
        window = (start or (today or timezone.localdate()), end)

    ids = wi.work_population_ids(
        user,
        value,
        today=today,
        # The narrowed list when `?too_vastutaja=` applied, the shared read
        # otherwise. Never the shared read when narrowing applied.
        items=items if items is not None else shared_items,
        responsible=responsible,
        window=window,
    )
    return queryset.filter(pk__in=ids)


def status_q(key: str) -> Q:
    """The condition behind one `?olek=` value — and behind its segment's count.

    One answer for the list and for the number on the segment that opens it, so
    the two cannot drift apart (`register_views._segment_counts`). An unknown value is
    no condition, as `koik` is.
    """
    if key == "avatud":
        return Q(is_open=True)
    if key == "suletud":
        return Q(is_open=False)
    if key == "arhiiv":
        return Q(record_mode=RecordMode.ARCHIVE)
    return Q()


def _keys_q(relation: str, keys: list[str]) -> Q:
    """Matters linked to any of ``keys`` over a many-to-many, without a fan-out.

    A subquery rather than a join: a Teema in two chosen Valdkonnad is one row,
    not two, and the register's count needs no ``DISTINCT`` for it. `puudub`
    is «no link at all».
    """
    condition = Q()
    named = [key for key in keys if key != selectors.MISSING]
    if named:
        condition |= Q(pk__in=Matter.objects.filter(**{f"{relation}__key__in": named}).values("pk"))
    if selectors.MISSING in keys:
        condition |= Q(**{f"{relation}__isnull": True})
    return condition


def _apply_multi_value(queryset: QuerySet[Matter], user: Any, params: Any) -> QuerySet[Matter]:
    """Every dimension of :data:`MULTI_VALUE_PARAMS`: OR within one, AND across them.

    A value that cannot be read (a malformed person id, an unknown opinion
    word) empties the register rather than being skipped: dropping it would
    show *more* rows than the address asks for, which is the one direction a
    filter must never err in.
    """
    owners = values_of(params, "vastutaja")
    if owners:
        condition = Q()
        for value in owners:
            if value == selectors.MISSING:
                condition |= Q(owner__isnull=True)
                continue
            # A hand-edited URL must not reach the database as a malformed UUID.
            try:
                condition |= Q(owner_id=uuid.UUID(value))
            except ValueError:
                return queryset.none()
        queryset = queryset.filter(condition)
    stages = values_of(params, "hetkeseis")
    if stages:
        condition = Q(stage__key__in=[key for key in stages if key != selectors.MISSING])
        if selectors.MISSING in stages:
            condition |= Q(stage__isnull=True)
        queryset = queryset.filter(condition)
    tracks = values_of(params, "menetlusliik")
    if tracks:
        queryset = queryset.filter(
            track__in=["" if value == selectors.MISSING else value for value in tracks]
        )
    for name, relation in (
        ("valdkond", "policy_areas"),
        ("silt", "tags"),
        (LEGAL_INSTRUMENT_PARAM, "legal_instruments"),
    ):
        keys = values_of(params, name)
        if keys:
            queryset = queryset.filter(_keys_q(relation, keys))
    modes = values_of(params, "liik")
    if modes:
        queryset = queryset.filter(record_mode__in=modes)
    opinions = values_of(params, "arvamus")
    if opinions:
        if any(value not in OPINION_STATES for value in opinions):
            return queryset.none()
        condition = Q()
        for value in opinions:
            condition |= opinion_state_q(user, value)
        queryset = queryset.filter(condition)
    return queryset


def _asks_for_onenote_archive(params: Any) -> bool:
    """Whether the address itself asks for the OneNote archive Teemad (docs/adr/0285)."""
    return (
        MatterOrigin.LEGACY_ONENOTE.value in (params.get("paritolu") or "").split(",")
        and params.get("andmed") != selectors.DATA_CLASS_REAL
    )


def apply_register_filters(
    queryset: QuerySet[Matter],
    user: Any,
    params: Any,
    *,
    today: date | None = None,
    shared_items: list[Any] | None = None,
    keep_onenote_archive: bool = False,
) -> tuple[QuerySet[Matter], dict[str, str]]:
    """Narrow an already-authorized register queryset by every `?` parameter.

    Returns the queryset and the date echo the controls redisplay. Free text
    (`?q=`) is applied by the view *before* this, so that everything here
    narrows an already-searched population and the count beside the search box
    is the count of the list under it.

    ``shared_items`` is forwarded untouched to :func:`filter_by_work_state`,
    which documents what it must be. It is read only when `?too=` is present.

    The closed archive Teemad made from OneNote pages (docs/adr/0285) are on no
    list, «Suletud» and «Kõik» included, unless `?paritolu=` names their origin.
    A statistic's drill-through (`?andmed=paris`) leaves them out even then: it
    opens what the figure counted, and no figure counts them.
    ``keep_onenote_archive`` is for «Täpsem otsing» alone, where search finds them.
    """
    if not keep_onenote_archive and not _asks_for_onenote_archive(params):
        queryset = queryset.without_onenote_archive()  # type: ignore[attr-defined]
    queryset = queryset.filter(status_q(params.get("olek", "avatud")))

    if params.get("ulatus", "koik") == "minu":
        queryset = queryset.filter(Q(owner=user) | Q(collaborators=user))

    # `puudub` is the one word every dimension uses for "this field is empty",
    # so that the *Määramata* bucket on a chart is a link like any other bar
    # rather than a number the reader has to take on trust (Stage-2E brief 42).
    queryset = _apply_multi_value(queryset, user, params)
    if origin := params.get("paritolu"):
        # Comma-separated, because one statistic legitimately means two origins:
        # a register row is `LEGACY_IMPORT` or an archive row somebody activated
        # (`PROMOTED_LEGACY`), and the bar counting both has to open both.
        queryset = queryset.filter(origin__in=origin.split(","))
    year_error = ""
    if year := params.get("aasta"):
        queryset = filter_by_reporting_year(queryset, year)
        if year != selectors.UNKNOWN_YEAR and read_reporting_year(year) is None:
            # The value narrowed the register to nothing *because it could not
            # be read*, which is a different fact from «no Teema matches» and
            # has to be said differently (QA-07).
            year_error = YEAR_FILTER_ERROR
    if closed_year := params.get(CLOSED_YEAR_PARAM):
        # `closed_at`, not the reporting year. "Suletud teemasid 2026" on the
        # Aruandlus rail counts the files the department *finished* this year,
        # which is a different question from which year a file belongs to — a
        # 2024 consultation closed in 2026 is one of 2026's completions.
        # An unreadable year empties the list rather than being ignored, so the
        # rows never contradict the chip above them. A year outside the
        # supported range is unreadable in the same way, and used to pass this
        # test and raise inside the ORM instead (CORR-02).
        year = year_from(closed_year)
        if year is None:
            queryset = queryset.none()
        else:
            queryset = queryset.filter(closed_at__year=year)
    if source := params.get("allikas"):
        if source == SOURCE_SEVERAL:
            queryset = queryset.annotate(
                source_page_count=Count("source_pages", distinct=True)
            ).filter(source_page_count__gte=2)
        else:
            has_page = Exists(MatterSourcePage.objects.filter(matter=OuterRef("pk")))
            queryset = queryset.annotate(has_source_page=has_page).filter(
                has_source_page=source == SOURCE_PRESENT
            )
    if action_filter := params.get("tegevus"):
        queryset = selectors.filter_by_next_action(queryset, user, action_filter, today)
    if work_state := params.get(WORK_PARAM):
        queryset = filter_by_work_state(
            queryset,
            user,
            work_state,
            (params.get(WORK_RESPONSIBLE_PARAM) or "").strip(),
            today,
            (params.get(WORK_WINDOW_START_PARAM) or "").strip(),
            (params.get(WORK_WINDOW_END_PARAM) or "").strip(),
            shared_items=shared_items,
        )
    for parameter, (field, many) in ORGANISATION_FILTERS.items():
        raw = params.get(parameter)
        if not raw:
            continue
        if raw == selectors.MISSING:
            # "No sender recorded" over a plural relation is still one condition:
            # the outer join produces a single null row for a Matter with no
            # link at all, so no duplicate is possible here.
            queryset = queryset.filter(**{f"{field}__isnull": True})
            continue
        try:
            queryset = queryset.filter(**{f"{field}__id": uuid.UUID(raw)})
        except ValueError:
            queryset = queryset.none()
        else:
            if many:
                queryset = queryset.distinct()
    # The convenience filter, beside the two precise ones rather than instead of
    # them. Nothing stored is collapsed: this is an OR over two columns that
    # keep their separate meanings (Stage-2E.1 brief 11F).
    if involved := params.get("asutus"):
        if involved == selectors.MISSING:
            # «Määramata» over both directions at once: no sender recorded and
            # no addressee either. The control has always offered this option
            # and the filter has always answered it with an empty register,
            # because `puudub` reached `uuid.UUID()` and was refused as
            # unreadable — a dead option above a list of nothing, which is
            # precisely the lie the "unreadable empties the list" rule exists to
            # prevent. Two conditions rather than one: the outer join over the
            # plural sender relation produces a single null row for a Matter
            # with no link at all, so no duplicate is possible here either.
            queryset = queryset.filter(
                source_organisations__isnull=True, addressee_organisation__isnull=True
            )
        else:
            try:
                queryset = queryset.filter(
                    selectors.organisation_involved_q(uuid.UUID(involved))
                ).distinct()
            except ValueError:
                queryset = queryset.none()
    if materials := params.get("materjalid"):
        queryset = selectors.filter_by_materials(queryset, user, materials)
    # The two structured facts Teemad became the discovery surface for. Both
    # consult a child table and both scope it to this reader before the
    # existence test contributes anything, exactly as `?materjalid=` and
    # `?tegevus=` above do (docs/adr/0071).
    if victory := params.get(VICTORY_PARAM):
        queryset = filter_by_work_victory(queryset, user, victory)
    window, commencement_echo = commencement_window(params)
    commencement = params.get(COMMENCEMENT_PARAM, "")
    if commencement or window is not None:
        queryset = filter_by_commencement(queryset, user, commencement, window)
    # After every authorization-bearing filter above, and applied to the scoped
    # queryset rather than the raw table. Data class narrows what is already
    # visible; it never decides what is visible (Agent-C brief 14, 50).
    queryset = selectors.filter_by_data_class(
        queryset, params.get("andmed", selectors.DATA_CLASS_ALL)
    )

    queryset, echo = apply_date_filters(queryset, params)
    if not echo.get("vahemik_viga"):
        queryset, window_echo = apply_child_windows(queryset, user, params)
        echo |= window_echo
    # One echo for the controls to redisplay. The commencement window keeps its
    # own reader because it narrows a child table rather than a Matter column,
    # but what it hands back is the same shape and is merged here so the view
    # has one place to look.
    # `aasta_viga` rides in the echo because the echo is already «what the
    # controls have to redisplay», and a message under the box somebody typed in
    # is exactly that. Empty unless the value was unreadable, so nothing renders
    # on the ordinary path.
    return queryset, {**echo, **commencement_echo, "aasta_viga": year_error}


def register_query(params: Any, **changes: str | None) -> str:
    """The address a reader is at, with some parameters replaced.

    The one idea of what a register link is, so a column heading, a value inside
    a row and a sort arrow cannot each invent their own. Everything not named
    survives — `q`, every structured filter, the sort, the page size — because
    every one of these controls *narrows* what is on screen rather than
    replacing it (docs/adr/0071).

    ``None`` removes a parameter, which is what *Kõik* means on a heading's menu
    and what the × on a filter chip already does.

    `leht` is dropped, and only `leht`. A different population starts at its
    first page; carrying the number over would land somebody on page seven of a
    list that now has three, and the register would answer with nothing while
    the chip above it said the filter had matched.

    Takes a ``QueryDict`` — a ``dict`` has no ``urlencode`` — so a caller
    without a request passes an empty one rather than ``{}``.
    """
    query = params.copy()
    for name, value in changes.items():
        if value is None:
            query.pop(name, None)
        else:
            query[name] = value
    query.pop("leht", None)
    return str(query.urlencode())


def as_text(params: Any) -> QueryDict:
    """A parameter mapping as the register reads one: every value a string, none lost.

    The view is handed a ``QueryDict``, where every value already is one. A KPI
    counting *through* this pipeline is handed a plain dict it built itself, and
    a UUID or an integer in there reaches code that reasonably calls ``.strip()``
    or ``.split(",")`` on it and raises. Normalising once here means a caller can
    write ``{"suletud": year}`` and get the same answer as the URL it links to
    — which is the whole point of counting through the same call.

    A ``QueryDict`` in, or a dict whose value is a list, keeps **every** value:
    the earlier ``{key: value for key, value in params.items()}`` kept the last
    one only, so a count over ``?hetkeseis=a&hetkeseis=b`` counted ``b``.
    """
    text = QueryDict(mutable=True)
    if hasattr(params, "lists"):
        for key, values in params.lists():
            text.setlist(key, ["" if value is None else str(value) for value in values])
    elif hasattr(params, "items"):
        for key, value in params.items():
            many = value if isinstance(value, list | tuple) else [value]
            text.setlist(key, ["" if one is None else str(one) for one in many])
    return text


def register_population(
    user: Any,
    params: Any,
    *,
    today: date | None = None,
    population: QuerySet[Matter] | None = None,
    shared_items: list[Any] | None = None,
) -> QuerySet[Matter]:
    """The rows ``matters:matter_list?<params>`` holds for these structured filters.

    The filters only: ``?q=`` and the status a commencement view defaults to are
    not read here. A caller holding a reader's whole address — an export, a
    selection acted on — reads it through `app.matters.register_selection`.

    De-duplicated exactly as the register paginates it — ``.distinct()``
    whenever a join can repeat a row (`distinct_if_fans_out`, AUD-001) — because
    a count taken without it would exceed the list by however many join rows a
    plural filter produced, which is precisely the "card says 15, list shows
    14" failure this module exists to make impossible.

    Deliberately *not* ``matter_list_queryset``: that annotates six correlated
    subqueries so a row can render *viimane tegevus*, and a KPI renders no rows
    at all. The visibility scope is identical, which is the part that has to be.

    ``population`` is an authorized queryset the caller has already resolved,
    for the one shape that asks this question several times about one reader.
    ``visible_to`` asks the database whether this person holds a break-glass
    grant, so four calls to it for four figures on one page is four identical
    lookups. It must be ``Matter.objects.visible_to(user)`` or a narrowing of
    it; anything wider would be this function counting rows the reader may not
    see (app/core/authorization.py).

    ``shared_items`` is the same offer one level down: a page that has already
    read the work model hands it over rather than making every `?too=` figure
    read it again. :func:`filter_by_work_state` documents what it must be.
    """
    base = Matter.objects.visible_to(user) if population is None else population
    queryset, _ = apply_register_filters(
        base, user, as_text(params), today=today, shared_items=shared_items
    )
    return distinct_if_fans_out(queryset)


# ---------------------------------------------------------------------------
# Saved views
#
# The register has always kept its whole state in the URL: a narrowing is a link
# somebody can bookmark, paste into a chat and reach with Back (master
# specification 7.4). A saved view is therefore not a stored object — it is a
# *named* URL, and naming four of them removes the four filter combinations
# everybody rebuilds by hand every morning (design handoff 2d).
#
# Nothing here introduces persistence. There is no model, no user-preferences
# table and no session state: adding one would give the product a second place
# where "what am I looking at" lives, and the first place already survives a
# refresh, a colleague and a browser restart.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SavedView:
    """One named narrowing, its count, and the link that reproduces it."""

    key: str
    label: str
    params: dict[str, str]
    count: int
    active: bool
    #: Rendered in the warning tint. Reserved for a view whose whole point is
    #: that it should be empty, so a number beside it is a number to act on.
    warn: bool = False

    @property
    def query(self) -> str:
        return urlencode(self.params)


def _month_bounds(today: date) -> tuple[date, date]:
    """The first and last day of ``today``'s month."""
    first = today.replace(day=1)
    last = date(
        first.year + (1 if first.month == 12 else 0),
        1 if first.month == 12 else first.month + 1,
        1,
    ) - timedelta(days=1)
    return first, last


def saved_view_definitions(today: date) -> list[tuple[str, str, dict[str, str], bool]]:
    """The four approved views, as the register parameters that define them.

    The parameters *are* the definition. The count is produced by running
    exactly these through the register's own filter pipeline and the link is
    exactly these as a query string, so a chip reading *12* opens twelve rows —
    the same discipline every figure on Ülevaade already keeps
    (app/matters/dashboard.py, master specification 18.9).
    """
    first, last = _month_bounds(today)
    return [
        ("minu", "Minu avatud", {"olek": "avatud", "ulatus": "minu"}, False),
        (
            "kuu",
            "Tähtaeg sel kuul",
            {
                "olek": "avatud",
                "tahtaeg_alates": format_estonian_date(first),
                "tahtaeg_kuni": format_estonian_date(last),
            },
            False,
        ),
        (
            "vastutajata",
            "Vastutajata",
            {"olek": "avatud", "vastutaja": selectors.MISSING},
            True,
        ),
        ("osakond", "Kogu osakond", {"olek": "avatud"}, False),
    ]


def _comparable(params: Any) -> dict[str, tuple[str, ...]]:
    """A parameter mapping as a set of values per key, ignoring order and blanks."""
    text = as_text(params)
    return {
        key: tuple(sorted(set(values)))
        for key, values in ((key, [v for v in text.getlist(key) if v]) for key in text)
        if values
    }


def _current_view_params(params: Any) -> dict[str, tuple[str, ...]]:
    """What the reader is looking at now, comparably to a view's definition.

    `?leht=` is pagination rather than a narrowing, and an absent `olek` means
    `avatud` — that is the register's own default, so a bare `/teemad/` and
    `/teemad/?olek=avatud` are the same view and must not light up two
    different chips.
    """
    current = _comparable(params)
    current.pop("leht", None)
    if "olek" not in current:
        # A blank `olek` is a choice, «every state», and not an absent one.
        current["olek"] = ("koik",) if "olek" in as_text(params) else ("avatud",)
    return current


def saved_views(user: Any, params: Any, *, today: date | None = None) -> list[SavedView]:
    """The chip strip above the filters, counted for this reader.

    Four counts, whatever the register holds — the query cost does not grow with
    the number of rows, the number of colleagues or the page somebody is on.
    """
    today = today or timezone.localdate()
    current = _current_view_params(params)
    # Resolved once for all four. `visible_to` asks the database about
    # break-glass grants, and four chips are not four different readers.
    population = Matter.objects.visible_to(user)
    views = [
        SavedView(
            key=key,
            label=label,
            params=view_params,
            count=register_population(
                user, view_params, today=today, population=population
            ).count(),
            active=current == _comparable(view_params),
            warn=warn,
        )
        for key, label, view_params, warn in saved_view_definitions(today)
    ]
    # A warning view at zero is a warning about nothing (01-EHITUSJUHIS §3.3:
    # never a zero), so «Vastutajata · 0» is left out rather than shown — the
    # owner, 2026-12-14. Kept while it is the view being read, so the chip that
    # names the current list never vanishes from under it.
    return [view for view in views if not (view.warn and view.count == 0 and not view.active)]

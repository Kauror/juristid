"""Teemad: the register, its column headings, «Täpsem otsing», assigning an
owner from a row and the institution chooser.

The register's results are one fragment, re-rendered whole rather than patched:
the count, the chips and the rows come from one query set in one render, so they
cannot disagree.

Out of `app/matters/views.py`, which was split by page. Shared helpers come
from `app/matters/view_support.py`, never from `views.py`. The routes in
`urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import date
from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Page, Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.decorators.http import require_http_methods, require_safe

from app.accounts.models import User
from app.accounts.naming import disambiguated_names
from app.accounts.selectors import (
    assignable_business_users,
    is_person_identifier,
    named_owner_in,
    owner_filter_choices,
)
from app.core.authorization import (
    distinct_if_fans_out,
    may_assign_work,
)
from app.core.dates import (
    format_estonian_date,
    parse_flexible_date,
)
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.middleware import is_htmx
from app.core.request_params import digits_or_none
from app.intelligence import commencements
from app.intelligence.selectors import (
    VISIBLE_VICTORY_STATUS,
)
from app.intelligence.selectors import work_victory_years as victory_years
from app.legacy_import.register_display import (
    snapshot_label,
    source_instructions_for,
)
from app.matters import (
    register_columns,
    register_filters,
    register_selection,
    saved_views,
    selectors,
    work_items,
)
from app.matters.assignment_services import assign_matter
from app.matters.enums import (
    MatterOrigin,
    RecordMode,
)
from app.matters.matter_edit_forms import MatterFieldForm
from app.matters.matter_edit_services import MatterFieldConflict, guard_matter_field_revision
from app.matters.models import (
    Matter,
)
from app.matters.source_ownership import ownership_by_matter
from app.matters.view_support import (
    PAGE_SIZE_ALL,
    PAGE_SIZE_CHOICES,
    PAGE_SIZE_PARAM,
    _safe_next,
    get_visible_matter,
)
from app.organisations.models import Organisation
from app.search import services as search_services
from app.submissions import embedded as opinions
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.enums import Track
from app.workflow.models import StageVocabulary

#: How many register rows a page holds, and the sizes a reader may choose
#: instead. Twelve by default: the v2 design puts the Arvamused section under
#: the register, and twenty-five rows made a reader scroll past the whole
#: register to find out that the page had a second half (02-EKRAANID §C).
#:
#: `koik` is a real option and is bounded rather than unlimited — a register of
#: two and a half thousand rows rendered in one response is a page nobody waits
#: for, and the bound is high enough that «kõik» means it for every filtered
#: view anybody actually opens.
PAGE_SIZE = 12
PAGE_SIZE_ALL_BOUND = 2000


def page_size_from(raw: str | None) -> tuple[int, str]:
    """How many rows this request asks for, and which chip is marked.

    Anything unrecognised falls back to the default rather than raising or
    emptying the list: a hand-edited URL should show the register, not an
    argument about it.
    """
    value = (raw or "").strip()
    if value == PAGE_SIZE_ALL:
        return PAGE_SIZE_ALL_BOUND, PAGE_SIZE_ALL
    # ASCII digits only: `²` passed `isdigit()` and raised in `int()`
    # (QA-SUBDOCS-01).
    number = digits_or_none(value)
    if number is not None and number in PAGE_SIZE_CHOICES:
        return number, str(number)
    return PAGE_SIZE, str(PAGE_SIZE)


# ---------------------------------------------------------------------------
# Teemad
# ---------------------------------------------------------------------------


#: Human labels for the filter chips. The chip and the query string are built
#: from the same place, so what is on screen cannot disagree with the URL.
FILTER_LABELS = {
    "ulatus": "Ulatus",
    "vastutaja": "Vastutaja",
    "hetkeseis": "Hetkeseis",
    "menetlusliik": "Menetlusliik",
    "valdkond": "Valdkond",
    "silt": "Silt",
    "liik": "Kirje liik",
    # Three dimensions the register gained so that a statistic can open the
    # exact population it counted. Each one is the *same* condition the chart
    # used — imported from `selectors`, not restated — because a drill-through
    # that filters slightly differently from the bar above it is worse than no
    # drill-through at all (Stage-2E brief 38, 66).
    "aasta": "Aruandlusaasta",
    "paritolu": "Päritolu",
    "allikas": "Ajalooline allikas",
    "tegevus": "Järgmine tegevus",
    # The dated-work populations Ülevaade counts. A dimension of its own rather
    # than more values on `tegevus`, because it is not about the open action at
    # all: a passed `Oluline tähtaeg` is late work on a Matter that may carry no
    # action whatsoever (app/matters/work_items.py).
    "too": "Töö seis",
    "too_vastutaja": "Töö vastutaja",
    # The window `?too=tahtaeg-vahemik` reads. Companions to `?too=`, like the
    # responsible above them: they narrow it and select nothing on their own.
    "too_alates": "Töö alates",
    "too_kuni": "Töö kuni",
    # What the register recorded about the drafting step. A dimension of its own
    # rather than a synonym for `tegevus`: a Matter can carry a next action and
    # an unfinished opinion at the same time, and they are different questions
    # (app/matters/register_filters.py, ADR 0021).
    "arvamus": "Arvamus",
    # Two organisation filters, never one. `KELLELT` and `KELLELE` are
    # different facts and the register itself changed which one its single
    # counterparty column meant in 2020, so a combined filter would answer a
    # question nobody asked (Stage-2E brief 27).
    "saatja": "Algataja või saatja",
    "adressaat": "Adressaat",
    # The two structured facts Teemad became the discovery surface for when the
    # separate Tähtajad destination was retired. Properties of a Matter, so they
    # narrow the register like any other dimension rather than opening a list of
    # their own (docs/adr/0071).
    "toovoit": "Töövõit",
    "joustumine": "Jõustumine",
    "joustub_alates": "Jõustub alates",
    "joustub_kuni": "Jõustub kuni",
    # Stage 2E.1. The convenience filter sits *beside* the two precise ones and
    # never replaces them: `asutus` asks "was this body involved at all", which
    # is the question somebody has when they cannot remember which direction a
    # letter went (Stage-2E.1 brief 11F).
    "asutus": "Asutus",
    "loodud_alates": "Loodud alates",
    "loodud_kuni": "Loodud kuni",
    "saabus_alates": "Saabus alates",
    "saabus_kuni": "Saabus kuni",
    "tahtaeg_alates": "Tähtaeg alates",
    "tahtaeg_kuni": "Tähtaeg kuni",
    # Owner's brief of 2026-11-02. The legal instrument is a governed
    # vocabulary (taxonomy.LegalInstrumentType); the windows read child records
    # as this reader may see them (register_filters.apply_child_windows), and
    # «Muudetud» is the record's own modification stamp, never «Viimane
    # tegevus».
    register_filters.LEGAL_INSTRUMENT_PARAM: "Õigusakt",
    register_filters.SENT_START_PARAM: "Saadetud alates",
    register_filters.SENT_END_PARAM: "Saadetud kuni",
    register_filters.STEP_START_PARAM: "Järgmise tegevuse kuupäev alates",
    register_filters.STEP_END_PARAM: "Järgmise tegevuse kuupäev kuni",
    register_filters.ACTIVITY_START_PARAM: "Viimane tegevus alates",
    register_filters.ACTIVITY_END_PARAM: "Viimane tegevus kuni",
    "muudetud_alates": "Muudetud alates",
    "muudetud_kuni": "Muudetud kuni",
    "materjalid": "Materjalid",
    # Real business data or development data. Sits with the other dimensions
    # rather than beside the status segments, because it narrows the population
    # like any filter and belongs in the same chip row and the same shared URL
    # (Agent-C brief 24, 26).
    "andmed": "Andmed",
    # The closing year, which is not the reporting year. Ülevaade's Aruandlus
    # rail counts what the department finished this year and used to link to
    # every closed Matter there has ever been.
    "suletud": "Suletud aastal",
}

#: What `?materjalid=` reads as in a chip.
MATERIAL_LABELS = {
    selectors.MATERIALS_PRESENT: "Failid olemas",
    selectors.MATERIALS_ABSENT: "Failid puuduvad",
}

#: What `?andmed=` reads as, in the chip and in the control. `Kõik` is the
#: default and therefore never becomes a chip — a chip for the absence of a
#: filter is noise the reader has to learn to ignore.
DATA_CLASS_LABELS = {
    selectors.DATA_CLASS_ALL: "Kõik",
    selectors.DATA_CLASS_REAL: "Päris",
    selectors.DATA_CLASS_TEST: "Test",
}

#: Every filter parameter the register understands, plus the sort and the free
#: text. Used to decide whether `Tühjenda kõik` has anything to clear and to
#: build the hidden inputs the search box carries, so a dimension added to
#: `FILTER_LABELS` is picked up by both without a second list to keep in step.
#:
#: The commencement presentation's own parameters are in it too
#: (docs/adr/0158): `Tühjenda kõik` returns to the bare register, and a view
#: switch left behind with no Jõustumine filter would be a word nothing reads.
REGISTER_PARAMS = (
    *FILTER_LABELS,
    "olek",
    "jarjestus",
    "q",
    *commencements.PRESENTATION_PARAMS,
)

#: The dimensions a commencement presentation is a presentation *of*. Removing
#: the last of them by its chip also removes the presentation parameters.
COMMENCEMENT_DIMENSIONS = (
    register_filters.COMMENCEMENT_PARAM,
    register_filters.COMMENCEMENT_START_PARAM,
    register_filters.COMMENCEMENT_END_PARAM,
)

#: Suffix of a parameter that steers a *control* rather than the population.
#: The organisation chooser's own search box lives inside the filter form, so
#: submitting the form carries whatever was typed into it. That text narrows a
#: list of options and nothing else — it must not survive into a shared link,
#: and `Tühjenda kõik` must not leave it behind looking like a filter that is
#: still applied.
CONTROL_PARAM_SUFFIX = "_otsing"


def _is_control_param(name: str) -> bool:
    return name.endswith(CONTROL_PARAM_SUFFIX)


def _page_size_options(params: Any, current: str) -> list[dict[str, Any]]:
    """The «näita korraga» chips, each carrying the whole address it belongs to."""
    options: list[dict[str, Any]] = []
    for key in (*(str(size) for size in PAGE_SIZE_CHOICES), PAGE_SIZE_ALL):
        query = params.copy()
        query.pop("leht", None)
        query[PAGE_SIZE_PARAM] = key
        options.append(
            {
                "key": key,
                "label": "kõik" if key == PAGE_SIZE_ALL else key,
                "query": query.urlencode(),
                "active": key == current,
            }
        )
    return options


#: How each `?arvamus=` value reads in a chip and in the control.
OPINION_LABELS = {
    register_filters.OPINION_DRAFTING: "Koostamisel",
    register_filters.OPINION_SENT: "Saadetud",
}

#: How each `?tegevus=` value reads in the control and in a filter chip.
#: Wording matters here: a review date that has arrived is "ülevaatus käes",
#: never "hilinenud". Neither option names the stored kind — the classification
#: is not something a reader is asked to hold (ADR 0054).
#:
#: `hilinenud` reads «Üle aja» and not «Tähtaeg möödas». This filter selects
#: exactly one thing — an open `DO` + `DEADLINE` whose own date has passed
#: (`selectors._open_action_condition`) — and that date is the lawyer's own
#: plan, which the product no longer calls a tähtaeg anywhere it is displayed.
#: The register's *mixed* deadline populations keep the word, because they
#: genuinely hold `Arvamuse tähtaeg` and `Oluline tähtaeg` as well
#: (`work_items.WORK_POPULATION_LABELS`, docs/adr/0054 §Amendment).
NEXT_ACTION_LABELS = {
    "puudub": "Puudub",
    "hilinenud": "Üle aja",
    selectors.REVIEW_DUE: "Ülevaatus käes",
}

#: How each `?toovoit=` value reads in the control and in a chip. A year is not
#: in here: it is offered as its own option list, and read back as itself.
VICTORY_LABELS = {
    register_filters.FACT_PRESENT: "Töövõiduga",
    register_filters.FACT_ABSENT: "Ilma töövõiduta",
}

#: The same for `?joustumine=`. Two words rather than a checkbox, because the
#: absence is a question people genuinely ask of this register — «millised aktid
#: ei ole veel jõustumas».
COMMENCEMENT_LABELS = {
    register_filters.FACT_PRESENT: "Jõustumisega",
    register_filters.FACT_ABSENT: "Ilma jõustumiseta",
}

#: The register's status tabs: Avatud | Suletud | Kõik (owner's brief of
#: 2026-11-06, UI-06). «Arhiiv» is no longer one of them. It never was a
#: status: archive is a record mode (`RecordMode.ARCHIVE`) and an archived file
#: is open or closed like any other, so the tab answered a Kirje liik question
#: from the status row. That question is asked in Täpsem otsing under Kirje
#: liik (`?liik=ARCHIVE`, with any status).
STATUS_SEGMENTS = (
    ("avatud", "Avatud"),
    ("suletud", "Suletud"),
    ("koik", "Kõik"),
)

#: An address that still carries the retired tab's `?olek=arhiiv` keeps
#: exactly what it meant — every archive record, open or closed
#: (`register_filters.status_q`) — and says so in the chip row, because no tab
#: lights up for it any more. Its `×` widens to every status, which is the
#: archive filter removed and nothing else.
LEGACY_ARCHIVE_STATUS = "arhiiv"
LEGACY_ARCHIVE_CHIP = ("Kirje liik", "Arhiiv (avatud ja suletud)")


def _narrows_beyond_status(params: Any) -> bool:
    """Whether the address names a search word or a filter, not only a status."""
    return any(
        value
        for name in ("q", *FILTER_LABELS)
        for value in (params.getlist(name) if hasattr(params, "getlist") else [params.get(name)])
    )


#: The extra figure `_segment_counts` reads beside the segments (A-08).
OPEN_ARCHIVE_COUNT = "avatud_arhiiv"


def _open_archive_split(params: Any, counts: dict[str, int]) -> dict[str, Any] | None:
    """«Avatud» split into open work and open archive records, each a link (A-08).

    Only on the open view with no record-mode filter of its own, and only when
    the population holds an open archive record: otherwise «Avatud» already is
    the open work Osakond counts. Each link is the current address with `liik`
    set, so it opens exactly the rows its number counts.
    """
    if params.get("olek", "avatud") != "avatud" or params.getlist("liik"):
        return None
    archive = counts.get(OPEN_ARCHIVE_COUNT, 0)
    if not archive:
        return None

    def narrowed(mode: str) -> str:
        query = params.copy()
        query["olek"] = "avatud"
        query["liik"] = mode
        query.pop("leht", None)
        return query.urlencode()

    return {
        "full": counts["avatud"] - archive,
        "full_query": narrowed(RecordMode.FULL.value),
        "archive": archive,
        "archive_query": narrowed(RecordMode.ARCHIVE.value),
    }


def _segment_counts(user: Any, params: Any = None, searched: Any = None) -> dict[str, int]:
    """Every segment's count in one statement, scoped before anything is counted.

    One filtered `COUNT(DISTINCT id)` per segment over the reader's own
    population, each segment's condition being `register_filters.status_q` —
    the one the list it opens is filtered by. Distinct, because the scope joins
    the collaborators table (`app.core.authorization.scoped_count`).

    Each segment links to the current address with only `olek` changed, so
    when that address searches or filters, the count is of *that* population:
    «Suletud · 1» opens one row (QA-02, QA01-N4). Still one statement — the
    search and the filters narrow the population as a subquery, the same
    pipeline the list itself runs (`register_selection`), with every status.

    ``searched`` is the list's own population after the search and before the
    status (`before_status`): its matched ids were read once, so the counts
    narrow by them rather than searching again (QRY-06).
    """
    population = Matter.objects.visible_to(user)
    if params is not None and _narrows_beyond_status(params):
        every_status = params.copy()
        every_status["olek"] = "koik"
        every_status.pop("leht", None)
        selection = register_selection.selection_from(user, every_status)
        base = searched if searched is not None else selection.searched(population)
        narrowed, _echo = selection.filtered(base)
        population = population.filter(pk__in=narrowed.values("pk"))
    counts = {
        key: Count("id", distinct=True, filter=register_filters.status_q(key))
        for key, _label in STATUS_SEGMENTS
        if key != "koik"
    }
    # A-08: «Avatud» holds open ARCHIVE records as well as open work, while
    # Osakond and every work surface count open FULL only. The split is read in
    # the same statement, so the page can say what the number holds.
    counts[OPEN_ARCHIVE_COUNT] = Count(
        "id",
        distinct=True,
        filter=register_filters.status_q("avatud") & Q(record_mode=RecordMode.ARCHIVE),
    )
    return population.aggregate(koik=Count("id", distinct=True), **counts)


def _status_options(
    request: HttpRequest,
    params: Any,
    searched: Any = None,
    counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    current = params.get("olek", "avatud")
    if counts is None:
        counts = _segment_counts(request.user, params, searched)
    options = []
    for key, label in STATUS_SEGMENTS:
        query = params.copy()
        query["olek"] = key
        query.pop("leht", None)
        options.append(
            {
                "key": key,
                "label": label,
                "active": current == key,
                "count": counts[key],
                "query": query.urlencode(),
            }
        )
    return options


#: The sort vocabulary is the selection pipeline's (app/matters/register_selection.py),
#: so the table and its export cannot order differently. Re-exported under the
#: names this module has always used.
SORT_FIELDS = register_selection.SORT_FIELDS
DEFAULT_SORT = register_selection.DEFAULT_SORT
DATE_SORT_ASC = register_selection.DATE_SORT_ASC
DATE_SORT_DESC = register_selection.DATE_SORT_DESC
ACTIVITY_SORT_NEWEST = register_selection.ACTIVITY_SORT_NEWEST
ACTIVITY_SORT_OLDEST = register_selection.ACTIVITY_SORT_OLDEST

#: How each sort reads in the Järjestus control. Every value the register
#: understands is offered there, including the four a heading sets: a sort a
#: heading can reach and the panel cannot is a state somebody arrives at and
#: then loses the moment they submit the panel — the select would post its first
#: option and silently undo their ordering (brief 16, 20).
SORT_LABELS = {
    # `Vaikimisi`, not `Viide`: the reference is no longer anywhere on this page,
    # so an option naming it asked somebody to sort by a value they cannot see.
    # The value behind it is untouched (review of PR #72, §18).
    "reference": "Vaikimisi",
    # Named for what it sorts by. `?jarjestus=updated` orders on
    # `Matter.updated_at` — when the row was last *written* — which the Viimane
    # tegevus column deliberately does not show (ADR 0026).
    "updated": "Viimati muudetud",
    # Named for the column it reads rather than for the word «Tähtaeg», which
    # now belongs to two different sorts on one page: this one orders on the
    # Matter's own `Arvamuse tähtaeg`, and the Kuupäev pair below orders on
    # whatever the row is actually showing.
    "deadline": "Arvamuse tähtaeg",
    "title": "Pealkiri",
    DATE_SORT_ASC: "Kuupäev — varaseim enne",
    DATE_SORT_DESC: "Kuupäev — hiliseim enne",
    ACTIVITY_SORT_NEWEST: "Viimane tegevus — uusim enne",
    ACTIVITY_SORT_OLDEST: "Viimane tegevus — vanim enne",
}


# ---------------------------------------------------------------------------
# The register's interactive column headings
#
# Hetkeseis, Vastutaja and Järgmiseks filter; Kuupäev and Viimane tegevus sort.
# Nothing here is a second filter system: a heading writes the same `?`
# parameter Täpsem otsing writes, produces the same chip, and reads its own
# active state back out of the address — so the panel, the chips and the heading
# cannot disagree, because there is only one of them (docs/adr/0071).
#
# The *option lists* are deliberately not built here. Hetkeseis offers
# `stages`, Vastutaja offers `owners` and Järgmiseks offers
# `next_action_options` — the same three context variables the Täpsem otsing
# panel's own selects are rendered from. A heading with its own catalogue would
# be a second population to keep in step, which is exactly the defect the
# organisation chooser cost a round to find (docs/adr/0071, Asutus pool).
# ---------------------------------------------------------------------------

#: What a register link is, reused rather than redefined — so a heading, a value
#: inside a row and a sort arrow cannot each invent their own idea of which
#: parameters survive (app/matters/register_filters.py).
register_query = register_filters.register_query

#: Each filtering heading: the word the column has always carried, and how its
#: trigger is named to assistive technology. The visible label is *inside* the
#: accessible name, so the two cannot drift apart and a voice user asking for
#: «Hetkeseis» reaches the control they can see (WCAG 2.5.3).
#:
#: The heading's own word, not the chip's. `?tegevus=` appears above the table
#: as «Järgmine tegevus» because a chip has to say which dimension it is; the
#: column it belongs to has been «Järgmiseks» since the register was drawn, and
#: renaming a column to match a chip would be this change editing a product
#: decision it was not asked about.
#:
#: The third entry is the column's own width class, which stays with the
#: heading: `table-layout: fixed` takes the register's geometry from the head
#: row, so a `<th>` that lost its class would resize the column under it
#: (static/css/app.css, `.table--register`).
COLUMN_FILTERS = (
    ("hetkeseis", "Hetkeseis", "table__stage", "filtreeri hetkeseisu järgi"),
    ("vastutaja", "Vastutaja", "table__owner", "filtreeri vastutaja järgi"),
    ("tegevus", "Järgmiseks", "table__action", "filtreeri järgmise tegevuse järgi"),
)


#: Each sortable heading, as the label it carries and the two orderings its
#: activations cycle through. A cycle entry is (parameter value, what
#: ``aria-sort`` calls the resulting order, what the link that reaches it does).
#:
#: **`aria-sort` describes the column, not the click.** Kuupäev opens on
#: *varaseim enne* and that is an ascending column; Viimane tegevus opens on
#: *uusim enne*, which is the same first click and a **descending** column. A
#: heading that announced "ascending" while showing the newest date at the top
#: would be telling a screen-reader user the opposite of what is on the screen
#: (WAI-ARIA 1.2, `aria-sort`).
#:
#: The two open differently on purpose: earliest-first is what somebody means by
#: sorting a column of things still to come, and newest-first is what they mean
#: by sorting a column of things that have already happened.
SORT_COLUMNS: dict[str, tuple[str, tuple[str, str, str], tuple[str, str, str]]] = {
    "kuupaev": (
        "Kuupäev",
        (DATE_SORT_ASC, "ascending", "järjesta varaseim enne"),
        (DATE_SORT_DESC, "descending", "järjesta hiliseim enne"),
    ),
    "viimane": (
        "Viimane tegevus",
        (ACTIVITY_SORT_NEWEST, "descending", "järjesta uusim enne"),
        (ACTIVITY_SORT_OLDEST, "ascending", "järjesta vanim enne"),
    ),
}


def _sort_column(
    params: Any,
    current: str,
    label: str,
    first: tuple[str, str, str],
    second: tuple[str, str, str],
) -> dict[str, Any]:
    """One sortable heading: where its next activation goes, and where it is now.

    Three states, in one cycle. Unsorted, then this column one way, then the
    other, then back to the register's own order — so the heading that turned
    the ordering on is also the heading that turns it off, and nobody has to
    find the Järjestus control to undo a click (brief 9, 12).

    ``aria-sort`` carries the same three states to a screen reader, which is the
    only reason the arrow beside the label may stay decorative.
    """
    following: str | None
    if current == first[0]:
        direction, following, hint = first[1], second[0], second[2]
    elif current == second[0]:
        direction, following, hint = second[1], None, "taasta vaikimisi järjestus"
    else:
        direction, following, hint = "none", first[0], first[2]
    return {
        "label": label,
        "direction": direction,
        "hint": hint,
        "query": register_query(params, jarjestus=following),
    }


#: Which catalogue column each filtering heading belongs to.
_FILTER_COLUMN = {"hetkeseis": "hetkeseis", "vastutaja": "vastutaja", "tegevus": "jargmiseks"}


def _column_headings(params: Any, keys: Any) -> dict[str, Any]:
    """The interactive headings for the columns actually shown."""
    headings = register_heading_controls(params)
    headings["column_filters"] = {
        name: column
        for name, column in headings["column_filters"].items()
        if _FILTER_COLUMN[name] in keys
    }
    return headings


def _extra_heading(params: Any, column: Any, sort: str) -> dict[str, Any]:
    """One added column's heading: its words, and a sort link where the register sorts it."""
    return {
        "key": column.key,
        "heading": column.heading,
        "sort_query": register_query(params, jarjestus=column.sort) if column.sort else "",
        "is_sorted": bool(column.sort) and sort == column.sort,
    }


def register_heading_controls(params: Any) -> dict[str, Any]:
    """What the interactive headings need, beside the option lists they share.

    Built before the fragment branch in :func:`matter_list`, because the live
    search replaces the results region and the table's own head is inside it: a
    heading that lost its menu or its sort arrow on the first keystroke would be
    a control that works until you use the control beside it (brief 21).
    """
    sort = params.get("jarjestus", DEFAULT_SORT)
    return {
        "column_filters": {
            name: {
                "value": (
                    register_filters.values_of(params, name)
                    if name in register_filters.MULTI_VALUE_PARAMS
                    else params.get(name, "")
                ),
                "label": label,
                "cell": cell,
                "accessible": accessible,
                # What *Kõik* points at: this address minus this one dimension.
                "clear_query": register_query(params, **{name: None}),
            }
            for name, label, cell, accessible in COLUMN_FILTERS
        },
        "column_sorts": {
            key: _sort_column(params, sort, label, first, second)
            for key, (label, first, second) in SORT_COLUMNS.items()
        },
    }


def _named_by_pk(model: Any, raw: str) -> Any:
    """Look a row up by primary key without trusting the string.

    `Model.objects.filter(pk="mitte-uuid")` is not an empty result — it is a
    `ValidationError` from the field, and it takes the whole register page down
    with a 500. The register's own *filters* already guard against this by
    parsing the UUID first; the code that renders a filter *chip* did not, so a
    hand-edited or truncated URL crashed the page it was describing.

    Returns None for anything unparseable, and the caller falls back to showing
    the raw value — which is the honest thing to put in a chip for a filter that
    matched nothing.
    """
    try:
        return model.objects.filter(pk=uuid.UUID(raw)).first()
    except (ValueError, AttributeError, TypeError):
        return None


def _filter_display(request: HttpRequest, name: str, value: str) -> str:
    """Show the reader a name, not a primary key.

    The `puudub` sentinel is resolved *first*. Every branch below looks a value
    up by primary key, and `pk="puudub"` is not a failed lookup — it is a
    ValidationError that takes the whole register page down with it. Found by
    the first CI round, on `?vastutaja=puudub`.

    Malformed UUIDs are the same failure one step along, and were found the same
    way: `?asutus=mitte-uuid` 500ed while `?asutus=puudub` did not. Both go
    through `_named_by_pk` now.
    """
    if value == selectors.MISSING:
        return "Määramata"
    if name == "vastutaja":
        # Resolved inside this reader's own authorized register, not against
        # `User.objects`. A crafted `?vastutaja=<uuid>` must not answer with the
        # name of somebody who owns only work this reader may not see — the
        # option list is already bounded that way and the chip has to agree
        # (app/accounts/selectors.py `named_owner_in`, AUTH-003).
        if not is_person_identifier(value):
            # Not an identifier at all, so it names nobody and hiding it would
            # only leave the reader guessing what they had filtered by.
            return value
        person = named_owner_in(Matter.objects.visible_to(request.user), value)
        # The short name, matching the control the filter was chosen from: a
        # chip that reads "Vastutaja: Sandra Näidis" beside a select offering
        # "Sandra" looks like two different filters.
        #
        # An unresolvable value prints as unknown rather than as the raw UUID:
        # echoing the identifier back confirms nothing but reads like a fact.
        return person.get_short_name() if person else "tundmatu"
    if name == "hetkeseis":
        stage = StageVocabulary.objects.filter(key=value).first()
        return stage.label_et if stage else value
    if name == "menetlusliik":
        return dict(Track.choices).get(value, value)
    if name == "valdkond":
        area = PolicyArea.objects.filter(key=value).first()
        return area.name_et if area else value
    if name == register_filters.LEGAL_INSTRUMENT_PARAM:
        instrument = LegalInstrumentType.objects.filter(key=value).first()
        return instrument.label_et if instrument else value
    if name == "liik":
        return dict(RecordMode.choices).get(value, value)
    if name == "ulatus":
        return "Minu omad" if value == "minu" else "Kõik nähtavad"
    if name == "paritolu":
        labels = dict(MatterOrigin.choices)
        return ", ".join(labels.get(part, part) for part in value.split(","))
    if name == "aasta":
        return "Teadmata aasta" if value == selectors.UNKNOWN_YEAR else value
    if name == "allikas":
        if value == register_filters.SOURCE_SEVERAL:
            return "Mitu lähtelehte"
        return "Olemas" if value == register_filters.SOURCE_PRESENT else "Puudub"
    if name == "tegevus":
        return NEXT_ACTION_LABELS.get(value, value)
    if name == "too":
        return work_items.WORK_POPULATION_LABELS.get(value, value)
    if name == "too_vastutaja":
        person = _named_by_pk(User, value)
        return person.get_short_name() if person else value
    if name == "arvamus":
        return OPINION_LABELS.get(value, value)
    if name == register_filters.VICTORY_PARAM:
        # A year reads as the year. It is neither of the two words, and echoing
        # it back as typed is what makes «Töövõit: 2024» a chip somebody can act
        # on rather than a key.
        return VICTORY_LABELS.get(value, value)
    if name == register_filters.COMMENCEMENT_PARAM:
        return COMMENCEMENT_LABELS.get(value, value)
    if name in {"saatja", "adressaat", "asutus"}:
        organisation = _named_by_pk(Organisation, value)
        return organisation.name if organisation else value
    if name == "materjalid":
        return MATERIAL_LABELS.get(value, value)
    if name == "andmed":
        return DATA_CLASS_LABELS.get(value, value)
    if (
        name
        in (
            register_filters.WORK_WINDOW_START_PARAM,
            register_filters.WORK_WINDOW_END_PARAM,
            register_filters.COMMENCEMENT_START_PARAM,
            register_filters.COMMENCEMENT_END_PARAM,
        )
        or name in register_filters.DATE_FILTERS
        or any(name in pair for pair in register_filters.CHILD_WINDOWS)
    ):
        # The parameter may carry either form — the control submits Estonian and
        # an older link carries ISO — and the chip reads back the one way this
        # application writes a date. An unparseable value is shown as typed, so
        # a chip above an empty register says what emptied it.
        parsed = parse_flexible_date(value)
        return format_estonian_date(parsed) if parsed else value
    return value


def _without_dimension(params: Any, name: str, also: tuple[str, ...] = ()) -> str:
    """The same address, minus one narrowing dimension. The chip `×` contract.

    Every `×` in the chip row means the same thing — *stop narrowing by this
    one* — so every `×` is built here. It was not always: the free-text chip
    carried `cleared_query`, the address `Tühjenda kõik` uses, and therefore
    removed `q`, every structured filter and the sort together (R2-04). A
    control that says `Otsing: eelnõu ×` and silently clears `Hetkeseis`,
    `Vastutaja` and `Järjestus` is not a slower way to reach the same place;
    it is a different answer, and the reader has no way to see it happen.

    `leht` goes with it for the reason every other filter change drops it:
    widening the population renumbers the pages, so page 4 of the narrower
    list addresses rows that are no longer there. The page size (`kaupa`) and
    every dimension the reader did not click stay exactly as they were.
    """
    without = params.copy()
    without.pop(name, None)
    without.pop("leht", None)
    for companion in also:
        without.pop(companion, None)
    return without.urlencode()


def _owner_choices(owners: Any) -> list[tuple[str, str]]:
    """Vastutaja as (id, name) pairs, each name told apart among the same people."""
    people = list(owners)
    names = disambiguated_names(people)
    return [(str(person.pk), names.get(person.pk, str(person))) for person in people]


def _without_value(params: Any, name: str, value: str) -> str:
    """The same address minus one value of a multi-valued dimension (the chip `×`).

    «Hetkeseis: Ettevalmistus ×» beside «Hetkeseis: Kooskõlastus ×» removes the
    first and keeps the second; only the last value's `×` stops narrowing by the
    dimension altogether. `leht` goes for the reason `_without_dimension` gives.
    """
    without = params.copy()
    without.setlist(name, [kept for kept in params.getlist(name) if kept.strip() != value])
    if not without.getlist(name):
        without.pop(name, None)
    without.pop("leht", None)
    return without.urlencode()


def _active_filters(request: HttpRequest, params: Any) -> list[dict[str, Any]]:
    chips = []
    for name, label in FILTER_LABELS.items():
        if name in register_filters.MULTI_VALUE_PARAMS:
            for value in register_filters.values_of(params, name):
                chips.append(
                    {
                        "name": name,
                        "label": label,
                        "value": _filter_display(request, name, value),
                        "remove_query": _without_value(params, name, value),
                    }
                )
            continue
        value = params.get(name, "")
        if not value or (name == "ulatus" and value == "koik"):
            continue
        if name == "andmed" and value == selectors.DATA_CLASS_ALL:
            continue
        # `?too_vastutaja=` narrows `?too=` and does nothing on its own. A chip
        # for a parameter that changed no rows is a chip that says the list is
        # narrower than it is.
        if name in (
            register_filters.WORK_RESPONSIBLE_PARAM,
            register_filters.WORK_WINDOW_START_PARAM,
            register_filters.WORK_WINDOW_END_PARAM,
        ) and not params.get(register_filters.WORK_PARAM):
            continue
        # The last Jõustumine filter takes the commencement presentation with
        # it: what is left is the ordinary register, and the switch has nothing
        # to present (docs/adr/0158).
        also: tuple[str, ...] = ()
        if name in COMMENCEMENT_DIMENSIONS:
            remaining = params.copy()
            remaining.pop(name, None)
            if not commencements.presentation_available(remaining):
                also = commencements.PRESENTATION_PARAMS
        chips.append(
            {
                "name": name,
                "label": label,
                "value": _filter_display(request, name, value),
                "remove_query": _without_dimension(params, name, also),
            }
        )
    if params.get("olek") == LEGACY_ARCHIVE_STATUS:
        widened = params.copy()
        widened["olek"] = "koik"
        widened.pop("leht", None)
        label, value = LEGACY_ARCHIVE_CHIP
        chips.append(
            {"name": "olek", "label": label, "value": value, "remove_query": widened.urlencode()}
        )
    return chips


#: The one ordering, shared with every export of the table (register_selection).
_ordered = register_selection.ordered


# ---------------------------------------------------------------------------
# Täpsem otsing, grouped (owner's brief of 2026-11-06, UI-07 and UI-08)
#
# Presentation only. Every control writes the parameter it always wrote, so the
# grouping changes where a control sits and nothing about what an address means
# (tests/test_ui07_url_semantics.py holds a fixed list of incoming addresses to
# the result sets they had before).
# ---------------------------------------------------------------------------

#: The date block, in reading order: (legend, start parameter, end parameter).
#: Each window is its own fact and any number apply at once — arrival, the
#: Matter's own opinion deadline, the open step's date, an opinion actually
#: sent, a commencement, the last piece of work, the last save. Never one range
#: with a «which date» switch: that would make two constraints impossible.
PANEL_DATE_RANGES: tuple[tuple[str, str, str], ...] = (
    ("Saabunud", "saabus_alates", "saabus_kuni"),
    ("Arvamuse tähtaeg", "tahtaeg_alates", "tahtaeg_kuni"),
    (
        "Järgmise tegevuse kuupäev",
        register_filters.STEP_START_PARAM,
        register_filters.STEP_END_PARAM,
    ),
    ("Arvamus saadetud", register_filters.SENT_START_PARAM, register_filters.SENT_END_PARAM),
    (
        "Jõustub",
        register_filters.COMMENCEMENT_START_PARAM,
        register_filters.COMMENCEMENT_END_PARAM,
    ),
    (
        "Viimane tegevus",
        register_filters.ACTIVITY_START_PARAM,
        register_filters.ACTIVITY_END_PARAM,
    ),
    ("Kirjet muudetud", "muudetud_alates", "muudetud_kuni"),
)

#: The two disclosures and the parameters each holds. A shut group still lists
#: its active constraints as removable chips under its heading.
PANEL_GROUPS: dict[str, tuple[str, ...]] = {
    # The keys of `ORGANISATION_CHOOSER_FIELDS`, which is defined further down.
    "asutused": ("asutus", "saatja", "adressaat"),
    "muud": (
        "liik",
        register_filters.LEGAL_INSTRUMENT_PARAM,
        "paritolu",
        register_filters.VICTORY_PARAM,
        register_filters.COMMENCEMENT_PARAM,
        "materjalid",
        "andmed",
    ),
}

#: Dimensions a figure or a link can set and the panel has no control for.
#: Each is kept, deliberately, rather than given a control nobody asked for:
#: `silt` (Statistika's tag bars), `allikas` (source coverage), `suletud`
#: (Aruandlus' closing year), `loodud_*` (Saabunud's «loodud» figures) and the
#: three `?too=` companions (Osakond's per-person and windowed work). The form
#: carries them as hidden inputs, so «Filtreeri» never drops one, and says them
#: as chips with their own `×`.
PANEL_LINK_ONLY: tuple[str, ...] = (
    "silt",
    "allikas",
    register_filters.CLOSED_YEAR_PARAM,
    "loodud_alates",
    "loodud_kuni",
    register_filters.WORK_RESPONSIBLE_PARAM,
    register_filters.WORK_WINDOW_START_PARAM,
    register_filters.WORK_WINDOW_END_PARAM,
)


def _panel_context(
    params: Any, chips: list[dict[str, Any]], echo: dict[str, Any]
) -> dict[str, Any]:
    """What the grouped Täpsem otsing renders beyond the option lists."""
    chooser_terms = any(
        (params.get(f"{field}{CONTROL_PARAM_SUFFIX}") or "").strip()
        for field in ORGANISATION_CHOOSER_FIELDS
    )
    groups = {
        key: {"chips": [chip for chip in chips if chip["name"] in names], "open": False}
        for key, names in PANEL_GROUPS.items()
    }
    # A no-JavaScript institution search lands back here; its answer is inside.
    groups["asutused"]["open"] = chooser_terms

    def shown(name: str) -> str:
        # The parsed echo where there is one; the raw value otherwise, so a
        # window the pipeline stopped reading at (it returns at the first
        # unreadable date) is still in its box and survives the next submit.
        return str(echo.get(name) or params.get(name) or "")

    origins = dict(MatterOrigin.choices)
    origin = params.get("paritolu", "")
    return {
        "date_ranges": [
            {
                "label": label,
                "start": start,
                "end": end,
                "start_value": shown(start),
                "end_value": shown(end),
            }
            for label, start, end in PANEL_DATE_RANGES
        ],
        "panel_groups": groups,
        "panel_carried": [
            (name, value)
            for name in PANEL_LINK_ONLY
            for value in params.getlist(name)
            if value.strip()
        ],
        "panel_carried_chips": [
            chip for chip in chips if chip["name"] in PANEL_LINK_ONLY or chip["name"] == "olek"
        ],
        "paritolu_listed": origin in origins,
        "paritolu_label": ", ".join(origins.get(part, part) for part in origin.split(",")),
    }


def _wants_fragment(request: HttpRequest) -> bool:
    """Whether this request wants the results block rather than the whole page.

    The register answers on **one** URL. A dedicated fragment route would be the
    house pattern (``matters:timeline_page`` is one), but the live search has to
    push the address it was answered from, and pushing a fragment route would
    leave people with ``/teemad/tulemused/?q=...`` in the address bar and in the
    links they share.

    ``HX-History-Restore-Request`` is the exception that makes Back work. HTMX
    sends it when its history cache has expired and it needs the whole page
    again; answering that with a fragment would replace the document with a bare
    table (Stage-2E.1 brief 7).
    """
    return is_htmx(request) and request.headers.get("HX-History-Restore-Request") != "true"


#: What the empty register offers when the matches are simply somewhere else.
#:
#: `/teemad/?q=QA hiline` answered `0 teemat otsingule „QA hiline”` while the
#: filter chips on the same page read `Avatud · 17 · Suletud · 1 · Arhiiv · 1`
#: and the global search found the file immediately. The scoping is right — the
#: register opens on open work and must not silently widen itself — but a
#: dead-end empty state on a page that already knows the answer is not
#: (QA-019).
ELSEWHERE_HINT = "Vasteid leidub ka teistes olekutes."

#: The label on the link that widens the status filter. `Kõik`, because that is
#: the segment it switches to and the word already on the chip beside it — a
#: second name for one destination is a second thing to learn.
ELSEWHERE_LINK = "Kuva kõik olekud"


def _matches_elsewhere(request: HttpRequest, params: Any, queryset: Any) -> dict[str, Any] | None:
    """Whether this same search finds anything under a wider status, and where.

    **Only on an empty page, and only when a status filter is narrowing.** The
    count is one extra `COUNT(*)` over a queryset that is already built, run at
    most once per request and never when there are rows to show — so the
    ordinary register pays nothing for it.

    **Scoped before counted, like every other figure here.** ``queryset``
    arrives from `matter_list_queryset` through `visible_to` and through the
    free-text projection, so a restricted Matter cannot make the sentence
    appear. A count computed before authorization would be exactly the leak
    `_segment_counts` is careful about: «there is something you cannot see»
    is a disclosure.

    It does **not** widen the filter on the reader's behalf. It says a wider
    view has matches and offers the address; pressing it is their decision.
    """
    if params.get("olek", "avatud") == "koik":
        return None
    widened = params.copy()
    widened["olek"] = "koik"
    widened.pop("leht", None)
    total = register_filters.apply_register_filters(queryset, request.user, widened)[0]
    count = _count_matters(total)
    if not count:
        return None
    return {"count": count, "query": widened.urlencode(), "label": ELSEWHERE_LINK}


def _count_matters(queryset: Any) -> int:
    """How many distinct Matters a register queryset holds.

    Counted on the primary key alone. The register's queryset carries the eight
    correlated subqueries `matter_list_queryset` annotates for its columns, and
    `queryset.distinct().count()` makes the database evaluate all of them for
    every matching row just to count rows — about half a second per page for a
    reader on 5,000 Matters, against a few milliseconds this way. The filters
    stay: an annotation the WHERE clause refers to is kept under `values()`.
    """
    return queryset.order_by().values("pk").distinct().count()


class _RegisterPaginator(Paginator):
    """`Paginator`, counting the way `_count_matters` does, and paging before annotating.

    **The page is chosen on the primary key, then its rows are read** (2026-10-17
    audit, JPERF-007). The register's row query carries the correlated
    subqueries `matter_list_queryset` annotates for its cells, and PostgreSQL
    evaluated the ones it believes cheap for *every* visible Matter under the
    top-N sort, before the limit — ten thousand loops each to show twelve rows.
    So the page is first drawn as ids — the same filters, the same order, the
    same boundary, and an annotation stays in that query only where the filter
    or the sort refers to it — and the full row query then runs for those ids
    alone, its rows put back in the order the ids came in. Same rows, same
    order, same visibility; one more query, a few cheap ones instead of every
    subquery for every row.
    """

    @cached_property
    def count(self) -> int:
        return _count_matters(self.object_list)

    def page(self, number: Any) -> Any:
        number = self.validate_number(number)
        bottom = (number - 1) * self.per_page
        top = bottom + self.per_page
        if top + self.orphans >= self.count:
            top = self.count
        queryset = cast(Any, self.object_list)
        ids = list(queryset.values_list("pk", flat=True)[bottom:top])
        rows = {row.pk: row for row in queryset.filter(pk__in=ids)} if ids else {}
        return Page([rows[pk] for pk in ids if pk in rows], number, self)


#: Under the commencement presentation, always. A record that nobody entered is
#: not a commencement that does not exist, and the register cannot tell the
#: two apart — so it says how many files in the same narrowing carry none, and
#: that nothing is read out of a title or a sentence to fill the gap.
COMMENCEMENT_COVERAGE_NOTE = (
    "Jõustumised on näha ainult siis, kui need on teemale struktureeritult lisatud. "
    "Kuupäevi ei tuletata pealkirjast, Hetkeseisust ega Järgmiseks-tekstist."
)


def _commencement_context(
    request: HttpRequest,
    params: Any,
    queryset: Any,
    before_status: Any,
    status: str = "avatud",
    status_defaulted: bool = True,
) -> dict[str, Any]:
    """The register's Jõustumised presentation, when one is asked for.

    Nothing at all unless a Jõustumine filter is active, so the ordinary
    register renders exactly as before (docs/adr/0158). With one active, the
    switch is offered; with ``?vaade=`` set, the commencements of the
    already-filtered ``queryset`` are read through
    `app.intelligence.commencements` — reader-scoped before anything is
    bucketed or counted.

    ``before_status`` is the searched but otherwise unfiltered population, from
    which the coverage figure asks the register's own question: the same
    narrowing, with ``?joustumine=puudub`` instead of the commencement filter.

    ``status`` is the status the register was filtered by and
    ``status_defaulted`` whether the reader left it unchosen
    (`commencements.status_scope`). Under a presentation the unchosen status is
    `koik`, so the switch back to the Matter table writes it out: the three
    readings of one register keep one population.
    """
    if not commencements.presentation_available(params):
        return {}
    view = commencements.requested_view(params)
    switch = [
        {
            "key": key,
            "label": label,
            "active": key == view,
            "query": register_filters.register_query(
                params,
                **{
                    commencements.VIEW_PARAM: key or None,
                    # Leaving a presentation that defaulted to every status:
                    # the table would otherwise fall back to `avatud` and the
                    # same click would silently drop the closed files.
                    "olek": (
                        status if not key and status_defaulted and view else params.get("olek")
                    ),
                    # The month and the list's order are the presentation's
                    # own; leaving them behind on the Matter table would be
                    # parameters nothing on that page reads.
                    commencements.MONTH_PARAM: None,
                    commencements.SORT_PARAM: (
                        params.get(commencements.SORT_PARAM)
                        if key == commencements.VIEW_LIST
                        else None
                    ),
                    commencements.EXPAND_PARAM: (
                        params.get(commencements.EXPAND_PARAM)
                        if key == commencements.VIEW_LIST
                        else None
                    ),
                },
            ),
        }
        for key, label in commencements.VIEW_CHOICES
    ]
    context: dict[str, Any] = {"commencement_switch": switch, "commencement_view": view}
    if not view:
        return context

    window, _echo = register_filters.commencement_window(params)
    records = commencements.active_commencements(request.user, queryset, window)
    day = commencements.today()

    missing_params = params.copy()
    for name in (*COMMENCEMENT_DIMENSIONS, *commencements.PRESENTATION_PARAMS, "leht"):
        missing_params.pop(name, None)
    missing_params[register_filters.COMMENCEMENT_PARAM] = register_filters.FACT_ABSENT
    # The same status as the rows above it, written out: the link opens the
    # Matter table, whose own default would be `avatud`.
    missing_params["olek"] = status
    missing = _count_matters(
        register_filters.apply_register_filters(before_status, request.user, missing_params)[0]
    )
    context |= {
        "commencement_total": len(records),
        "commencement_coverage": {
            "note": COMMENCEMENT_COVERAGE_NOTE,
            "missing": missing,
            "missing_query": missing_params.urlencode(),
        },
        # Which files are in the view, by status, always said: the default
        # here (`koik`) is not the register's (`avatud`), so a reader must not
        # have to infer it from the segments (docs/adr/0158 §2). One link
        # narrows or widens it, writing `?olek=` explicitly.
        "commencement_status": {
            "label": commencements.STATUS_SCOPE_LABELS.get(
                status, commencements.STATUS_SCOPE_LABELS["koik"]
            ),
            "is_default": status_defaulted,
            "all": status not in ("avatud", "suletud", "arhiiv"),
            "open_query": register_filters.register_query(params, olek="avatud"),
            "all_query": register_filters.register_query(params, olek="koik"),
        },
    }

    if view == commencements.VIEW_LIST:
        sort = commencements.requested_sort(params)
        next_date_sort = (
            commencements.SORT_DATE_DESC
            if sort == commencements.SORT_DATE
            else commencements.SORT_DATE
        )
        context |= {
            # Bounded per bucket, counts exact (docs/adr/0158 §4, measured
            # 2026-10-13). The bound is in Python over rows already read, so the
            # query count does not move with the number of commencements.
            "commencement_buckets": commencements.bucketed(
                records,
                day=day,
                sort=sort,
                limit=commencements.BUCKET_LIMIT,
                expanded=(params.get(commencements.EXPAND_PARAM) or "").strip(),
                expand_query=lambda key: register_filters.register_query(
                    params, **{commencements.EXPAND_PARAM: key}
                ),
            ),
            "commencement_sort": sort,
            "commencement_sort_date_query": register_filters.register_query(
                params, **{commencements.SORT_PARAM: next_date_sort}
            ),
            "commencement_sort_matter_query": register_filters.register_query(
                params, **{commencements.SORT_PARAM: commencements.SORT_MATTER}
            ),
        }
        return context

    month = commencements.month_from(params.get(commencements.MONTH_PARAM), window, day)

    def day_query(cell: date) -> str:
        text = format_estonian_date(cell)
        return register_filters.register_query(
            params,
            **{
                commencements.VIEW_PARAM: commencements.VIEW_LIST,
                commencements.MONTH_PARAM: None,
                register_filters.COMMENCEMENT_START_PARAM: text,
                register_filters.COMMENCEMENT_END_PARAM: text,
            },
        )

    def month_query(target: date) -> str:
        return register_filters.register_query(
            params, **{commencements.MONTH_PARAM: commencements.month_key(target)}
        )

    context |= {
        "commencement_calendar": commencements.month_calendar(
            records, month=month, day=day, day_query=day_query
        ),
        "commencement_previous_month": month_query(commencements.shift_month(month, -1)),
        "commencement_next_month": month_query(commencements.shift_month(month, 1)),
        "commencement_this_month": month_query(day.replace(day=1)),
        "commencement_previous_label": commencements.month_label(
            commencements.shift_month(month, -1)
        ),
        "commencement_next_label": commencements.month_label(commencements.shift_month(month, 1)),
        # Where the undated rows are: the list has a bucket for them, a
        # calendar has no honest cell.
        "commencement_list_query": register_filters.register_query(
            params,
            **{commencements.VIEW_PARAM: commencements.VIEW_LIST, commencements.MONTH_PARAM: None},
        ),
        # The whole month as the list's window. Containment, so it holds this
        # month's days and the rows recorded to this month, and no quarter.
        "commencement_month_query": register_filters.register_query(
            params,
            **{
                commencements.VIEW_PARAM: commencements.VIEW_LIST,
                commencements.MONTH_PARAM: None,
                register_filters.COMMENCEMENT_START_PARAM: format_estonian_date(month),
                register_filters.COMMENCEMENT_END_PARAM: format_estonian_date(
                    commencements.month_end(month)
                ),
            },
        ),
    }
    return context


@require_safe
@login_required
def matter_list(request: HttpRequest) -> HttpResponse:
    """The register. Dense, filtered through the URL, paginated server-side.

    Stage 2E.1 puts a search box on it. ``?q=`` narrows the *whole* filtered
    population through the search projection — not the rows already rendered on
    the current page — and composes with every structured filter as an
    intersection, so ``?q=pakend&aasta=2024&vastutaja=...`` means all three at
    once (Stage-2E.1 brief 8, 9, 10).
    """
    params = request.GET
    # Contract A: search, status default, filters and sort are read once, by
    # the pipeline «Laadi Excel tabelis kuvatud infoga» reads too, so the
    # export cannot hold a row the table does not (app/matters/register_selection.py).
    selection = register_selection.selection_from(request.user, params)
    # Contract B: which columns Teemad shows. A heading sort that reads a
    # column the reader has hidden falls back to the default order, visibly,
    # and the export applies the same rule (app/matters/register_columns.py).
    column_keys = register_columns.chosen_keys(params)
    effective, sort_notice = register_columns.effective_sort(selection.sort, column_keys)
    if effective != selection.sort:
        selection = dataclasses.replace(selection, sort=effective)
    query = selection.query
    query_was_refused = selection.query_was_refused
    status, status_defaulted = selection.status, selection.status_defaulted
    status_params = selection.status_params
    sort = selection.sort
    scope = params.get("ulatus", "koik")
    # Applied first, so everything below narrows an already-searched population
    # and the count beside the box is the count of the list under it. A query
    # the search refuses is never run, and the page says so in the words
    # `/otsing/` uses rather than «0 teemat … ei andnud tulemusi».
    #
    # Held before the status filter narrows it, so an empty answer can ask the
    # one further question that is worth asking: «are the matches simply in
    # another status» (`_matches_elsewhere`, QA-019). Nothing is evaluated here.
    before_status = selection.searched(selectors.matter_list_queryset(request.user))
    queryset, date_echo = selection.filtered(before_status)
    segment_counts = _segment_counts(request.user, status_params, before_status)

    # The database orders, and it orders before the page boundary is drawn. A
    # sort applied to `page.object_list` would order the twenty-five rows that
    # happened to land on this page and call the result a sorted register
    # (brief 26).
    queryset = _ordered(queryset, sort, request.user)

    per_page, page_size_key = page_size_from(params.get(PAGE_SIZE_PARAM))
    # DISTINCT only when a join can repeat a row (AUD-001): on the default
    # register it bought nothing and cost every row's subqueries before the
    # page limit — and, in the production image, JIT compilation besides.
    paginator = _RegisterPaginator(distinct_if_fans_out(queryset), per_page)
    page = paginator.get_page(_page_number(params.get("leht")))

    query_without_page = params.copy()
    query_without_page.pop("leht", None)

    # `Tuhjenda koik` returns to the bare register rather than to "everything
    # except the one dimension I forgot to list".
    cleared = params.copy()
    for parameter in REGISTER_PARAMS:
        cleared.pop(parameter, None)
    cleared.pop("leht", None)
    for parameter in [name for name in cleared if _is_control_param(name)]:
        cleared.pop(parameter, None)

    chips = _active_filters(request, params)
    extra_columns = [
        column for column in register_columns.columns_for(column_keys) if not column.base
    ]
    if extra_columns and page.object_list:
        rows = list(page.object_list)
        facts = register_columns.load_facts(request.user, rows, extra_columns)
        cells = register_columns.row_cells(rows, column_keys, facts)
        for matter in rows:
            matter.register_cells = cells[matter.pk]
    _mark_source_held_owners(page.object_list)
    workers = list(assignable_business_users())
    context: dict[str, Any] = {
        "page": page,
        "paginator": paginator,
        "total": paginator.count,
        "query": query,
        "query_was_refused": query_was_refused,
        "max_query_characters": search_services.MAX_QUERY_CHARACTERS,
        "query_string": query_without_page.urlencode(),
        "cleared_query": cleared.urlencode(),
        # The free-text chip's own `×`, built like every sibling chip's rather
        # than aliased to `Tühjenda kõik` (R2-04).
        "cleared_search_query": _without_dimension(params, "q"),
        "has_any_filter": bool(chips or query),
        "source_instructions": source_instructions_for(page.object_list),
        "source_snapshot": snapshot_label(),
        # What the search box submits alongside `q`, so typing narrows the
        # chosen filters rather than silently widening the population.
        "carried_params": [
            (name, value)
            for name, values in params.lists()
            for value in values
            if name not in {"q", "leht"} and value and not _is_control_param(name)
        ],
        # The «näita korraga» control. Each option carries the whole current
        # address minus the page number, so choosing a size keeps every filter
        # and lands on the first page of the same population rather than on a
        # page number the smaller size no longer has.
        "page_size": page_size_key,
        "page_size_options": _page_size_options(params, page_size_key),
        # «kõik» is bounded (PAGE_SIZE_ALL_BOUND), so when the population is
        # larger the page says how many it shows and where the rest are, rather
        # than letting «kõik» read as all of them (PERF-05).
        "page_size_bound": (
            {"shown": per_page, "total": paginator.count}
            if page_size_key == PAGE_SIZE_ALL and paginator.count > per_page
            else None
        ),
        "status_options": _status_options(
            request, status_params, before_status, counts=segment_counts
        ),
        "open_archive_split": _open_archive_split(status_params, segment_counts),
        # `None` unless the page is empty *and* a status filter is narrowing —
        # the one case where the register knows something useful it was not
        # asked. One extra `COUNT(*)`, never on a page with rows.
        "matches_elsewhere": (
            _matches_elsewhere(request, status_params, before_status)
            if not page.object_list
            else None
        ),
        "elsewhere_hint": ELSEWHERE_HINT,
        "active_filters": chips,
        # Offered in the narrowing panel as well as reachable from a link: a
        # dimension a figure can set and the panel cannot is one somebody can
        # arrive at and never reproduce (Stage-2E brief 38).
        "work_state_options": list(work_items.WORK_POPULATION_LABELS.items()),
        "filters": {
            "olek": status,
            "ulatus": scope,
            "q": query,
            "asutus": params.get("asutus", ""),
            "materjalid": params.get("materjalid", ""),
            "andmed": params.get("andmed", selectors.DATA_CLASS_ALL),
            **date_echo,
            "vastutaja": register_filters.values_of(params, "vastutaja"),
            "hetkeseis": register_filters.values_of(params, "hetkeseis"),
            "menetlusliik": register_filters.values_of(params, "menetlusliik"),
            "valdkond": register_filters.values_of(params, "valdkond"),
            "silt": register_filters.values_of(params, "silt"),
            "liik": register_filters.values_of(params, "liik"),
            "paritolu": params.get("paritolu", ""),
            "aasta": params.get("aasta", ""),
            "allikas": params.get("allikas", ""),
            "tegevus": params.get("tegevus", ""),
            "arvamus": register_filters.values_of(params, "arvamus"),
            "toovoit": params.get(register_filters.VICTORY_PARAM, ""),
            "joustumine": params.get(register_filters.COMMENCEMENT_PARAM, ""),
            "too": params.get("too", ""),
            "saatja": params.get("saatja", ""),
            "adressaat": params.get("adressaat", ""),
            "oigusakt": register_filters.values_of(params, register_filters.LEGAL_INSTRUMENT_PARAM),
            "jarjestus": sort,
        },
        "nav_active": "teemad",
        # This page's table is the interactive one. The partial is shared with
        # Saabunud, which keeps its static headings and its plain cells: a
        # filtering control on a surface that has no filter parameters to write
        # would be a control that changes nothing (brief 23).
        "register_interactive": True,
        # A filter, not a chooser. `Vastutaja` here describes stored work, so
        # it offers the current department workers *and* everybody who actually
        # owns something in this register — a colleague who left with seventeen
        # files still open is precisely who somebody comes to this control
        # looking for, and the earlier narrowing left them reachable only by
        # typing a UUID into the address bar.
        #
        # Bounded by `visible_to`, and by that alone: the option list must not
        # name somebody who appears only on Matters this reader may not open.
        # Read before the register's own `vastutaja` filter, so selecting a name
        # does not reduce the select to that one name
        # (app/accounts/selectors.py `owner_filter_choices`, docs/adr/0036).
        #
        # These three are read *above* the fragment branch, unlike the option
        # lists below it, because the Vastutaja, Hetkeseis and Järgmiseks
        # headings are inside the results region the live search replaces. Two
        # small queries per keystroke — a vocabulary table of nine rows and one
        # union over owners — buy a heading that still has its menu after
        # somebody types (brief 21).
        "owners": owner_filter_choices(Matter.objects.visible_to(request.user)),
        "stages": StageVocabulary.objects.filter(is_active=True).order_by("sort_order"),
        "next_action_options": list(NEXT_ACTION_LABELS.items()),
        **_column_headings(params, column_keys),
        # «Vali veerud» (Teemad only): the chosen keys, the extra columns'
        # headings, the chooser and its reset. `columns` is what
        # matter_row.html reads; Saabunud passes none and keeps its six.
        "columns": column_keys,
        "extra_columns": [_extra_heading(params, column, sort) for column in extra_columns],
        "column_chooser": register_columns.chooser_options(column_keys),
        "columns_param": register_columns.columns_value(column_keys),
        "columns_are_default": register_columns.is_default(column_keys),
        "columns_reset_query": register_query(params, **{register_columns.COLUMNS_PARAM: None}),
        "chooser_carried": [
            (name, value)
            for name, values in params.lists()
            for value in values
            if name not in {register_columns.COLUMNS_PARAM, "leht"}
            and value
            and not _is_control_param(name)
        ],
        # In the fragment too: the rows' «Määra ▾» and the selection bar's
        # «Anna üle…» and «Saada vastutajale» are inside the results region.
        # Who a row may be handed to, current reader first. The same population
        # the Matter header's own control offers, so the two cannot disagree
        # about who work may be given to (app/accounts/selectors.py, ADR 0036).
        "assignable_people": _assignable_first(request.user, workers),
        # The same people, in the order `department_workers` reads them, as the
        # `colleagues` a first name is told apart among — the context
        # processor's lazy list, already read here (2026-10-28 audit, D-04).
        "colleagues": workers,
        # The row control is an assignment. Drawn by the `work.assign`
        # capability — both lawyer roles by default — and enforced by the route
        # and by `assign_matter` beneath it (docs/adr/0145 §3).
        "can_assign_owner": may_assign_work(request.user),
        "sort_notice": sort_notice,
        # Jõustumised as a presentation of this same filtered register, never
        # a page of its own (docs/adr/0158). Inside the fragment, because the
        # switch and the calendar sit in the results region a keystroke in the
        # search box replaces. Empty unless a Jõustumine filter is active.
        **_commencement_context(request, params, queryset, before_status, status, status_defaulted),
    }

    if _wants_fragment(request):
        # The whole results surface, not a patched piece of it: one render from
        # one queryset cannot disagree with itself about how many rows there are
        # (the convention this module opens with).
        #
        # Returned before the rest of the filter-control options are built.
        # Those populate selects that are not in this fragment, and a keystroke
        # must not pay for a list of organisations nobody is going to see
        # (brief 14). The three the column headings share are above, because
        # the headings *are* in this fragment.
        # The status segments and «Täpsem otsing»'s own search word sit outside
        # the swapped region; they come along out of band, so a tab or
        # «Filtreeri» pressed after typing keeps the word typed (QA01-N4).
        context["register_oob"] = True
        return render(request, "matters/partials/register_results.html", context)

    # Only on the full page, so after the fragment has returned. The chips sit
    # above the filter bar, outside the results region a keystroke swaps, and
    # four extra counts per keystroke would be four queries for something the
    # reader cannot even see move (Stage-2E.1 brief 14).
    context["saved_views"] = register_filters.saved_views(request.user, params)
    # The view is still the address, and «Kopeeri» still hands it over. Since
    # docs/adr/0222 a person may also keep it under a name of their own: what is
    # stored is the canonical query of the register's parameters, and the chips
    # are counted through the register's own pipeline in one statement
    # (app/matters/saved_views.py).
    context["current_view_url"] = request.build_absolute_uri()
    personal = saved_views.personal_views(request.user, params)
    context["personal_views"] = personal
    context["personal_views_shown"] = personal[: saved_views.VISIBLE_CHIPS]
    context["personal_views_hidden"] = max(0, len(personal) - saved_views.VISIBLE_CHIPS)
    context["personal_views_narrow"] = saved_views.NARROW_CHIPS
    context["personal_views_hidden_narrow"] = max(0, len(personal) - saved_views.NARROW_CHIPS)
    context["personal_views_max"] = saved_views.MAX_VIEWS
    context["current_view_query"] = saved_views.canonical_query(params)

    context |= {
        "tracks": Track.choices,
        # The governed vocabulary, so the register's filter offers exactly what
        # Uus teema and the Teema header offer (app/taxonomy/vocabulary.py).
        "policy_areas": selectable_policy_areas(),
        # The checkbox groups of Täpsem otsing (register_choice_group.html):
        # (value, words) pairs, values as the address carries them.
        "owner_choices": _owner_choices(context["owners"]),
        "stage_choices": [(stage.key, stage.label_et) for stage in context["stages"]],
        "area_choices": [(area.key, area.name_et) for area in selectable_policy_areas()],
        "instrument_choices": list(
            LegalInstrumentType.objects.filter(is_active=True)
            .order_by("sort_order", "label_et")
            .values_list("key", "label_et")
        ),
        "page_size_param": params.get(PAGE_SIZE_PARAM, ""),
        "record_modes": RecordMode.choices,
        "origins": MatterOrigin.choices,
        # Every ordering the register understands, including the four a column
        # heading sets. Built from one mapping rather than written out in the
        # template, so a sort the headings can reach and the panel cannot is not
        # expressible (brief 16).
        "sort_options": list(SORT_LABELS.items()),
        "opinion_options": list(OPINION_LABELS.items()),
        "victory_options": list(VICTORY_LABELS.items()),
        "commencement_options": list(COMMENCEMENT_LABELS.items()),
        # The years a work victory this reader may see was actually recorded
        # for, so choosing one shows something. Scoped by the same selector the
        # retired page used, over the same visible population — a year built
        # from rows the register cannot show would be a filter that empties the
        # page it is attached to (app/intelligence/selectors.py).
        "victory_years": victory_years(request.user, status=VISIBLE_VICTORY_STATUS),
        "material_options": sorted(MATERIAL_LABELS.items()),
        # Kõik first: it is the default, and the control should open on the
        # state the page is actually in.
        "data_class_options": [
            (selectors.DATA_CLASS_ALL, DATA_CLASS_LABELS[selectors.DATA_CLASS_ALL]),
            (selectors.DATA_CLASS_REAL, DATA_CLASS_LABELS[selectors.DATA_CLASS_REAL]),
            (selectors.DATA_CLASS_TEST, DATA_CLASS_LABELS[selectors.DATA_CLASS_TEST]),
        ],
        # One per dimension. The three controls are one partial over one
        # catalogue, and each has to offer and redisplay the body *it* filters
        # by (docs/adr/0071).
        "organisation_choosers": _organisation_choosers(params),
        **_panel_context(params, chips, date_echo),
    }

    # Arvamused, as this page's second section. Built after the fragment branch
    # above has already returned, so a keystroke in the register's search box
    # does not pay for an opinion list nobody is going to see — and the
    # section's own keystrokes go to its own route, never through here.
    #
    # Composed, not re-implemented: every population, every count and the whole
    # archive boundary come from the selectors the standalone Arvamused
    # workspace uses. This page decides where the section sits and nothing else
    # (app/submissions/embedded.py, docs/adr/0047).
    context |= opinions.embedded_context(request)

    return render(request, "matters/matter_list.html", context)


def _mark_source_held_owners(rows: Any) -> None:
    """Mark the ownerless rows whose «Vastutaja» only Lovable may set.

    `assign_matter` refuses a person's choice on them, so the row must not offer
    one. One bounded read, and only when an ownerless row is on the page.
    """
    unowned = [matter for matter in rows if matter.owner_id is None]
    if not unowned:
        return
    held = ownership_by_matter(unowned)
    for matter in unowned:
        ownership = held.get(matter.pk)
        matter.owner_set_by_source = ownership is not None and ownership.locks("owner")


def _assignable_first(reader: Any, people: list[User] | None = None) -> list[User]:
    """Everybody work may be given to, with the reader at the top.

    "(mina)" first because the commonest triage decision is *I will take this*,
    and a list that made somebody hunt for their own name in an alphabetical
    column would make the two-click gesture a three-click one. ``people`` is
    `assignable_business_users()` already read by the caller.
    """
    people = list(assignable_business_users()) if people is None else people
    return sorted(people, key=lambda person: (person.pk != getattr(reader, "pk", None),))


#: The register dimensions that name an institution, and what each is called on
#: screen. A parameter outside this mapping is a 404 rather than a field name
#: reflected back into the page.
#:
#: These strings are the legends the Täpsem otsing panel renders, read from here
#: rather than written into the template beside the include. The panel and the
#: HTMX fragment are the same partial, so two spellings of one legend meant the
#: control silently renamed itself the first time somebody typed into it — it
#: opened as «Asutus (saatja või adressaat)» and came back as «Asutus»
#: (docs/adr/0071).
ORGANISATION_CHOOSER_FIELDS = {
    "asutus": "Asutus (saatja või adressaat)",
    "saatja": "Saatja / algataja",
    "adressaat": "Adressaat",
}

#: How many organisations the chooser offers at a time. Enough to scan, few
#: enough that the response stays small on a catalogue with hundreds of rows.
ORGANISATION_CHOICES = 20


@login_required
@business_write_required
@require_http_methods(["POST"])
def assign_owner(request: HttpRequest, pk: Any) -> HttpResponse:
    """Give an unassigned Matter an owner, from the row it was read on.

    Nothing is done differently here from the header's own owner control: the
    same form validates the choice against `assignable_including`, and the same
    `assign_matter` service writes it, moves the open step that was following
    the previous owner — or, on a first assignment, the one nobody held — and
    records the change event. What is different is only
    where the reader ends up — back on the register, with their filters intact,
    because triaging four unassigned files should not cost four round trips
    through four Matter pages (app/matters/assignment_services.py, docs/adr/0036).
    """
    matter = get_visible_matter(request, pk)
    form = MatterFieldForm(request.POST, matter=matter)
    if not form.is_valid():
        messages.error(request, "Vigane väärtus.")
        return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))

    try:
        with transaction.atomic():
            # **The owner the row showed, or nothing** (QA-WORKFLOW-03,
            # docs/adr/0166 §1): the row posts the `owner` revision it was drawn
            # with, and a colleague's assignment since is refused rather than
            # silently handed on — the same guard, under the same lock, as the
            # header's `Vastutaja`. A missing token is a conflict here too.
            matter = guard_matter_field_revision(
                matter=matter, field="owner", expected=request.POST.get("revision")
            )
            assign_matter(matter=matter, owner=form.cleaned_data.get("owner"), actor=request.user)
    except MatterFieldConflict as conflict:
        current = conflict.current
        messages.error(
            request,
            f"«{current.title}» vastutajat on vahepeal mujal muudetud — "
            + (
                f"see on nüüd {current.owner.get_short_name()}."
                if current.owner
                else "teema on nüüd vastutajata."
            )
            + " Vaata see üle ja vali uuesti.",
        )
        # A plain form on a full page, so the answer is the register again with
        # the refusal on it and the stored owner in the row — the page-level
        # form of the header's 409.
        return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))
    except DomainError as error:
        messages.error(request, str(error))
    else:
        matter.refresh_from_db()
        messages.success(
            request,
            f"«{matter.title}» vastutaja on {matter.owner.get_short_name()}."
            if matter.owner
            else f"«{matter.title}» on nüüd vastutajata.",
        )

    return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))


def _organisation_options(term: str) -> list[Organisation]:
    """Organisations whose name or recorded alias matches what was typed.

    The canonical catalogue, ordered by name and carrying no counts.
    Deliberately not ordered by usage and deliberately not narrowed to bodies
    that appear on Matters this reader may see: either would make the *order* or
    the *membership* of this list a statement about restricted work
    (Stage-2E.1 brief 13).

    ``Organisation`` is shared reference data that the existing pickers already
    render in full, so listing it here discloses nothing new. Aliases
    participate because they are reviewed data — searching ``MKM`` should find
    the ministry filed under its full name (master specification 14.7).
    """
    catalogue = Organisation.objects.order_by("name")
    text = term.strip()
    if text:
        catalogue = catalogue.filter(
            Q(name__icontains=text) | Q(aliases__alias__icontains=text)
        ).distinct()
    return list(catalogue[:ORGANISATION_CHOICES])


def _organisation_or_none(raw: str) -> Organisation | None:
    """The chosen body, so the chooser keeps showing it after a search."""
    organisation: Organisation | None = _named_by_pk(Organisation, raw)
    return organisation


def _organisation_choosers(params: Any) -> list[dict[str, Any]]:
    """The three institution controls the Täpsem otsing panel renders.

    One catalogue, one partial, three dimensions — built here so the panel and
    the HTMX fragment cannot drift apart in what they offer, what they call
    themselves or what they redisplay (docs/adr/0071).

    **The typed term is read from the parameters, not assumed empty.** With
    scripting on, the search box swaps itself through
    :func:`organisation_choices` and this never matters. With scripting off — or
    before HTMX has loaded, or after it has failed — pressing Enter in that box
    submits the enclosing filter form, which lands back here carrying
    ``?asutus_otsing=kliima``. Rendering the unsearched first page in answer to
    that would be the control ignoring what somebody just typed into it, and
    since the unsearched page is the first twenty bodies alphabetically, the
    institution they were looking for is precisely the one it would not show.

    ``_otsing`` is a control parameter: `_is_control_param` keeps it out of the
    chips, out of `Tühjenda kõik` and out of the search box's carried inputs, so
    reading it here does not turn it into a filter.
    """
    choosers: list[dict[str, Any]] = []
    # The three choosers read one catalogue; with no term typed — the usual
    # page — they ask it the same question. Answered once per term (D-04).
    options: dict[str, list[Organisation]] = {}
    for field, label in ORGANISATION_CHOOSER_FIELDS.items():
        term = (params.get(f"{field}{CONTROL_PARAM_SUFFIX}") or "").strip()
        chosen = params.get(field, "")
        if term not in options:
            options[term] = _organisation_options(term)
        choosers.append(
            {
                "field": field,
                "field_label": label,
                "term": term,
                # A copy per chooser, so no template mutating one changes another.
                "organisation_options": list(options[term]),
                "chosen_organisation": _organisation_or_none(chosen),
                "chosen_value": chosen,
            }
        )
    return choosers


@require_safe
@login_required
def organisation_choices(request: HttpRequest) -> HttpResponse:
    """The searchable organisation control, re-rendered for what was typed.

    A server-backed chooser rather than a select carrying every institution: the
    real catalogue runs to hundreds, and the alternative the brief rules out — a
    wall of radio buttons — is unusable at that size. No frontend library is
    introduced; this is one HTMX swap of one labelled ``<select>`` (brief 13).

    All three institution dimensions come through here, and the context is built
    by the same function the full page builds it with — so a search cannot
    answer with a differently-labelled control, a different catalogue or a
    forgotten selection (:func:`_organisation_choosers`).
    """
    field = request.GET.get("vali", "asutus")
    if field not in ORGANISATION_CHOOSER_FIELDS:
        raise Http404("Tundmatu vali.")
    chooser = next(item for item in _organisation_choosers(request.GET) if item["field"] == field)
    return render(request, "matters/partials/organisation_choices.html", chooser)


def _page_number(raw: Any) -> Any:
    """``?leht=0`` or a negative page is the first page, not the last (L-177).

    Django's `get_page` answers any page below 1 with the last one.
    """
    try:
        number = int(str(raw))
    except (TypeError, ValueError):
        return raw
    return max(number, 1)

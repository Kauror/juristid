"""The Arvamused workspace: what Koda has written, from the two sources it has.

Until now an opinion could only be reached through the Matter that produced it.
That is the right place to *create* one and the wrong place to *find* one: the
question a lawyer actually asks is "what did we write about this", and answering
it meant knowing which of two and a half thousand register entries to open
first. Statistika grew a drill-through list to serve its own numbers
(app/reporting/views.py, `submissions_list`), which made the list exist but left
it inside a reporting tab, filtered by a reporting context, reachable only from
a chart.

This module is the selector layer for a first-class workspace instead. It reads
two genuinely different things and never blends them:

**Canonical Submissions** — what this system recorded Koda sending. A SENT
submission carries a recipient, a date and immutable final evidence, and every
future opinion count derives from it. Production holds zero, because the
canonical record starts when the department starts working here.

**The historical archive** — 767 letters really sent, held as bytes, catalogued
but never canonicalised. They are evidence of past work, not Submission rows,
and this module does not have a function that turns one into the other. That
conversion is P4's, it is gated, and a workspace that quietly performed it to
make a page look fuller would destroy the only distinction that lets anybody
tell a measured opinion from a filed one.

Authorization is borrowed, never re-derived. Submissions come through
``Submission.objects.visible_to``, which is the same child-visibility rule the
Matter page uses; the archive comes through ``search_archive``, which asks
``may_read_archive`` before it counts anything. Neither boundary is loosened to
make the workspace more complete — see ``docs/adr/0028``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db.models import Q, QuerySet

from app.core.request_params import digits_or_none, uuid_or_none
from app.core.text import folded_contains
from app.matters.models import Matter
from app.organisations.models import Organisation
from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionKind, SubmissionStatus
from app.submissions.models import (
    Submission,
    addressed_to,
    addressee_organisations,
    addressee_prefetch,
)
from app.workflow.dates import MAX_YEAR, MIN_YEAR, year_from

#: Rows per page. The same figure the archive browse uses, so the two tabs of
#: one workspace do not paginate differently.
PAGE_SIZE = 50

#: The longest search term accepted. Not a security boundary — the database
#: would cope — but an unbounded ``icontains`` over a text column is a way to
#: make one request expensive, and no real query is longer than this.
MAX_QUERY_CHARACTERS = 500


class SubmissionQueryRefused(ValueError):
    """A filter value this workspace will not run rather than guess at."""


#: ``?ainult=arvamused`` — the list narrowed to what a figure counts as an
#: opinion. A link from a figure that counts opinions carries it, so the list it
#: opens holds exactly the figure's rows (2026-10-28 audit, B-04).
OPINIONS_ONLY_PARAM = "ainult"
OPINIONS_ONLY = "arvamused"


def reportable_opinions[Rows: QuerySet[Any]](rows: Rows) -> Rows:
    """``rows`` without the sends that are not opinions (`NOT_AN_OPINION_KINDS`).

    An official «no comments» answer is a send and is listed, but it is not an
    opinion and is counted on its own (docs/adr/0174). The one spelling of that
    exclusion for a figure and the list it opens: Osakond's «Saadetud
    arvamusi» (`department_dashboard.sent_submissions`) and this workspace's
    ``?ainult=arvamused``.
    """
    return rows.exclude(kind__in=NOT_AN_OPINION_KINDS)


@dataclass(frozen=True)
class SentFilters:
    """What the reader narrowed the canonical list to.

    ``status`` defaults to SENT rather than to everything. A draft is somebody's
    unfinished work and belongs on their Matter, not in the department's record
    of what went out; showing both under one heading would make "how many
    opinions did we send" unanswerable from the page that appears to answer it.
    """

    query: str = ""
    year: str = ""
    #: One month inside `year`, as a number. Added so the Ulevaade figure
    #: *N esitatud arvamust augustis* has a real list behind it rather than
    #: sending the reader to a whole year and leaving them to count. Read-only
    #: and only meaningful beside a year (Ulevaade brief 21).
    month: str = ""
    status: str = SubmissionStatus.SENT
    kind: str = ""
    recipient_id: str = ""
    owner_id: str = ""
    #: `OPINIONS_ONLY` or nothing: whether sends that are not opinions are left
    #: out (`reportable_opinions`).
    only: str = ""

    @property
    def any_applied(self) -> bool:
        """Whether the reader narrowed anything beyond the default status."""
        return bool(
            self.query
            or self.year
            or self.month
            or self.kind
            or self.recipient_id
            or self.owner_id
            or self.only
            or self.status != SubmissionStatus.SENT
        )


def _matches(term: str) -> Q:
    """Free text over the fields somebody would actually paste.

    ``icontains`` rather than the search vector on purpose. This list is small
    by construction — it is what *this* system recorded sending — and a reader
    typing a reference or half a recipient's name wants a substring, not a
    stemmed match that drops the fragment they were sure about.

    The Teema's vastutaja is matched by name as well (owner's review
    2026-11-18: «marko» should find Marko Udras's opinions) — the current
    owner's display name, and the Lovable former owner's name, which the Teema
    already shows beside «Vastutaja» and its own search already reads.
    """
    return folded_contains(
        term,
        "title",
        "reference",
        "channel",
        "matter__title",
        "recipients__name",
        "matter__owner__display_name",
        "matter__former_owner_name",
    )


def listed(user: Any) -> QuerySet[Submission]:
    """What this reader may see here: no opinion of an archived OneNote page (docs/adr/0285)."""
    return (
        Submission.objects.visible_to(user)
        .not_deleted()
        .exclude(matter__in=Matter.objects.onenote_archive())
    )


def sent_queryset(user: Any, filters: SentFilters) -> QuerySet[Submission]:
    """Canonical submissions this reader may see, narrowed as asked.

    Authorization first and filters after, always. A filter applied to the
    unscoped manager would decide how many rows exist before asking whether this
    person may see any of them, and the count in the heading would be the tell.
    """
    rows = listed(user)

    status = (filters.status or "").strip().upper()
    if status and status != "KOIK":
        if status not in SubmissionStatus.values:
            raise SubmissionQueryRefused(f"Tundmatu olek: {status}.")
        rows = rows.filter(status=status)

    term = (filters.query or "").strip()
    if term:
        if len(term) > MAX_QUERY_CHARACTERS:
            raise SubmissionQueryRefused("Otsingutekst on liiga pikk.")
        # `distinct` because the recipient join multiplies a submission by its
        # recipients. Without it a letter to three ministries is three rows.
        rows = rows.filter(_matches(term)).distinct()

    if filters.year:
        # Refused with a sentence, the way the month below is, rather than
        # dropped: this workspace tells the reader what it would not do. The
        # range is the one every dated form enforces, and it used to be missing
        # here — `99999` passed `isdigit()` and raised inside the ORM (CORR-02).
        year = year_from(filters.year)
        if year is None:
            raise SubmissionQueryRefused(f"Aasta peab olema arv vahemikus {MIN_YEAR}-{MAX_YEAR}.")
        # On `sent_at`, not on the Matter's reference year: the question this
        # page answers is when the letter went out, and a 2024 file answered in
        # 2026 belongs in 2026.
        rows = rows.filter(sent_at__year=year)

    if filters.month:
        # ASCII digits only: `²` passed `isdigit()` and raised in `int()`
        # (QA-SUBDOCS-01), so it is refused with the same sentence as `13`.
        month = digits_or_none(filters.month, minimum=1, maximum=12)
        if month is None:
            raise SubmissionQueryRefused("Kuu peab olema arv vahemikus 1-12.")
        rows = rows.filter(sent_at__month=month)

    if filters.kind:
        if filters.kind not in SubmissionKind.values:
            raise SubmissionQueryRefused(f"Tundmatu liik: {filters.kind}.")
        rows = rows.filter(kind=filters.kind)

    # Identifiers are read as identifiers before they reach a UUID column, and
    # refused with a sentence like every other filter here: `?saaja=abc` used
    # to reach the ORM as typed (ENG-046).
    if filters.recipient_id:
        recipient_id = uuid_or_none(filters.recipient_id)
        if recipient_id is None:
            raise SubmissionQueryRefused("Saajat ei leitud.")
        # The addressee, never any recipient: an organisation only copied in
        # («teadmiseks») was not written to, and Statistika's own `?saaja=`
        # always knew that (ENG-061).
        rows = rows.filter(addressed_to(recipient_id))

    if filters.owner_id:
        owner_id = uuid_or_none(filters.owner_id)
        if owner_id is None:
            raise SubmissionQueryRefused("Vastutajat ei leitud.")
        # The Matter's responsible lawyer rather than `sent_by`: "whose opinion
        # is this" is a question about the work, and the person who pressed send
        # may have been covering.
        rows = rows.filter(matter__owner_id=owner_id)

    if filters.only:
        if filters.only != OPINIONS_ONLY:
            raise SubmissionQueryRefused(f"Tundmatu valik: {filters.only}.")
        rows = reportable_opinions(rows)

    # `addressee_rows`, the one collection the `Adressaat` cell prints: one
    # query for the page, however many rows it has (ENG-061).
    return rows.select_related("matter", "matter__owner", "final_version").prefetch_related(
        addressee_prefetch()
    )


#: The one status that means "being written now", which :func:`drafting`
#: counts.
DRAFTING_STATUS = SubmissionStatus.DRAFT


def drafting(user: Any, visible: QuerySet[Submission] | None = None) -> QuerySet[Submission]:
    """Canonical opinions this reader may see that are still being written.

    The *canonical* domain and only that. The 767 historical letters are held
    bytes catalogued as evidence of past correspondence — they are not
    Submission rows, they are finished rather than in preparation, and the
    conversion that would make some of them canonical is P4's and is gated. So
    an archive-heavy production database contributes exactly zero here, which is
    the honest answer to "how many opinions are we writing" (docs/adr/0028).

    ``visible`` is the already-scoped population, for a caller that has one:
    ``visible_to`` resolves the reader's scope on every call, and a page holding
    the answer already should not buy it twice. Omitted, it is resolved here.

    The condition is the one ``sent_queryset`` applies for ``?olek=DRAFT``, so
    the figure on Ülevaade and the list at ``/arvamused/?olek=DRAFT`` hold the
    same rows — and ``tests/test_overview_drilldowns.py`` asserts that against
    the view rather than trusting this comment.

    It is not the per-Matter «koostamisel» that Osakond and the register's
    ``?arvamus=`` count: since docs/adr/0149's amendment of 2026-11-11 that reads
    the opinion outcome, as Lovable does, and a draft is not an outcome
    (``app.matters.register_filters.opinion_state_q``).
    """
    rows = listed(user) if visible is None else visible
    return rows.filter(status=DRAFTING_STATUS)


def sent_counts(user: Any) -> dict[str, int]:
    """Headline figures for the workspace, before any filter is applied.

    Computed from the same visible queryset the list uses, so a reader is never
    told about submissions they cannot open.
    """
    visible = listed(user)
    return {
        "sent": visible.filter(status=SubmissionStatus.SENT).count(),
        "draft": visible.filter(status=SubmissionStatus.DRAFT).count(),
        "total": visible.count(),
    }


def sent_years(user: Any) -> list[int]:
    """The years the visible canonical record actually covers.

    Derived rather than a range, so the year control offers what exists instead
    of a decade of empty options.
    """
    values = listed(user).filter(sent_at__isnull=False).dates("sent_at", "year", order="DESC")
    return [value.year for value in values]


def recipient_options(user: Any) -> QuerySet[Organisation]:
    """Organisations that are the addressee of a submission this reader may see.

    Not every Organisation: offering the full reference list would advertise
    fifteen ministries as filters that all return nothing, and would leak the
    shape of restricted correspondence to a reader filtering their way through
    it.

    **Addressees only**, from the same collection the filter above applies. An
    organisation that was only copied in used to be offered here, and choosing
    it listed letters whose `Adressaat` did not name it (ENG-061). A deleted
    opinion is on no list, so its addressee is not offered for it either.
    """
    return addressee_organisations(listed(user)).order_by("name")

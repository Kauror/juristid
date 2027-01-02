"""The Arvamused workspace — two tabs over two genuinely different sources.

Kept in its own module rather than added to ``app/submissions/views.py``,
because that file is a set of write actions on one Matter's submission and this
is a reading destination for the whole department. Mixing them would put a
reading list beside a write POST and invite the next person to copy whichever
decorator was nearest. (Both are ``@login_required`` since docs/adr/0181,
which retired the persona-less ``@gate_required`` read.)

**Saadetud** is canonical: ``Submission`` rows, ``visible_to`` the reader,
defaulting to SENT. Production holds zero of them today, and the empty state
says why rather than looking like a failed query.

**Arhiivikirjad** is historical evidence: the 767 held letters, read through the same
``search_archive`` the administrative browse uses. It is offered only to readers
``may_read_archive`` admits, and the route refuses a crafted URL regardless.
Nothing here widens that boundary; ``docs/adr/0028`` decides it, and a workspace
wanting a fuller-looking page is not a reason to revisit an access decision.

**Failid teemata** is a third list while there are any: files that belong to no
Teema yet (`app/submissions/loose_file_views.py`, docs/adr/0289).

The two tabs never merge. An archive letter is not a Submission, and the day P4
canonicalises the defensible ones it will create real Submission rows that
appear in Saadetud on their own — which is why this module has no code that
would then need removing.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from app.core.decorators import viewer_for
from app.documents.loose_models import LooseFile
from app.legacy_import.opinion_access import may_read_archive, require_archive_reader
from app.legacy_import.opinion_search import (
    ArchiveFilters,
    ArchiveQueryRefused,
    archive_counts,
    search_archive,
    visible_archive,
)
from app.submissions import workspace
from app.submissions.embedded import (
    embedded_context,
    mark_final_version_readable,
    page_url,
    test_counted,
)
from app.submissions.enums import SubmissionKind, SubmissionStatus
from app.submissions.workspace import PAGE_SIZE, SentFilters, SubmissionQueryRefused

#: The workspace's tabs, in the order a reader should meet them: what this
#: system recorded, then what the department sent before it existed.
TABS: tuple[tuple[str, str, str], ...] = (
    ("saadetud", "Saadetud", "submissions:sent"),
    ("arhiiv", "Arhiivikirjad", "submissions:archive"),
)

#: The third tab, whose views are `app/submissions/loose_file_views.py`.
LOOSE_TAB = "failid"


def workspace_shell(request: HttpRequest, viewer: Any, tab: str) -> dict[str, Any]:
    """Everything both tabs need around their own content.

    ``can_read_archive`` is computed once here and used both to render the tab
    strip and to caption it. A reader who may not open the archive is told that
    it exists and that it is administrative — silently dropping the tab would
    read as "there is no archive", which is a different and untrue statement.
    """
    can_read_archive = may_read_archive(viewer)
    return {
        "tabs": TABS,
        "active_tab": tab,
        "can_read_archive": can_read_archive,
        "archive_total": archive_counts(viewer).get("total", 0) if can_read_archive else 0,
        "sent_counts": workspace.sent_counts(viewer),
        "loose_tab": tab == LOOSE_TAB or LooseFile.objects.visible_to(viewer).exists(),
        "loose_total": LooseFile.objects.visible_to(viewer).without_teema().count(),
        # Teemad, not an `arvamused` of its own: the bar no longer carries an
        # Arvamused item, and a page that marked a destination nobody can see
        # would leave the bar with nothing current on it while the reader is
        # plainly somewhere. Arvamused is part of the Teemad area now, and the
        # bar says which area they are in — which is what `is-active` has always
        # meant here (docs/adr/0047).
        "nav_active": "teemad",
    }


@require_safe
@login_required
def sent(request: HttpRequest) -> HttpResponse:
    """Saadetud — the canonical record of what Koda sent from this system."""
    viewer = viewer_for(request)
    filters = SentFilters(
        query=request.GET.get("q", "").strip(),
        year=request.GET.get("aasta", "").strip(),
        month=request.GET.get("kuu", "").strip(),
        status=request.GET.get("olek", SubmissionStatus.SENT).strip(),
        kind=request.GET.get("liik", "").strip(),
        recipient_id=request.GET.get("saaja", "").strip(),
        owner_id=request.GET.get("vastutaja", "").strip(),
        only=request.GET.get(workspace.OPINIONS_ONLY_PARAM, "").strip(),
    )

    refusal = ""
    rows: Any = []
    try:
        rows = workspace.sent_queryset(viewer, filters)
    except SubmissionQueryRefused as error:
        # Reported on the page rather than raised. A mistyped year is a typo,
        # and a 500 would lose the rest of the reader's filter state.
        refusal = str(error)
        rows = []

    paginator = Paginator(rows, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("leht"))
    # A Submission this reader may see can point at final evidence restricted
    # below it; the row then offers no link and names nothing (ENG-047).
    mark_final_version_readable(list(page.object_list), viewer)
    # A Kokkuvõte the AI helper wrote says so (owner, 16.12.2026).
    from app.ai_helpers import koda_said

    by_ai = koda_said.ai_written(page.object_list)
    for row in page.object_list:
        row.summary_by_ai = row.pk in by_ai

    query = request.GET.copy()
    query.pop("leht", None)

    return render(
        request,
        "submissions/sent.html",
        {
            **workspace_shell(request, viewer, "saadetud"),
            "ai_mark": koda_said.AI_MARK,
            "filters": filters,
            "refusal": refusal,
            "page": page,
            "total": paginator.count if not refusal else 0,
            # QA-03 / F-13: how many of them are a TEST Teema's.
            "test_total": test_counted(rows)["test"] if not refusal else 0,
            "query_string": query.urlencode(),
            "years": workspace.sent_years(viewer),
            "recipients": workspace.recipient_options(viewer),
            "kinds": SubmissionKind.choices,
            "statuses": status_options(filters.status),
        },
    )


@require_safe
@login_required
def archive(request: HttpRequest) -> HttpResponse:
    """Arhiivikirjad — the held historical letters, read-only.

    Read-only on purpose, and narrower than the administrative browse it shares
    a search function with: no candidate state, no link form, no withdraw
    action. Filing a letter onto a Matter is a business judgement with its own
    reviewer set (``may_manage_archive_links``); discovering that a letter
    exists is not, and conflating the two here would put a write control in
    front of every reader who may look.
    """
    viewer = viewer_for(request)
    # Raise rather than render an empty list. An empty archive tab and a refused
    # one look identical to a reader, and only one of them is true.
    require_archive_reader(viewer)

    filters = ArchiveFilters(
        query=request.GET.get("q", "").strip(),
        year=request.GET.get("aasta", "").strip(),
        linked=request.GET.get("seotud", "").strip(),
    )

    refusal = ""
    rows: Any = []
    try:
        rows = search_archive(user=viewer, filters=filters)
    except ArchiveQueryRefused as error:
        refusal = str(error)
        rows = []

    paginator = Paginator(rows, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("leht"))

    query = request.GET.copy()
    query.pop("leht", None)

    counts = archive_counts(viewer)

    return render(
        request,
        "submissions/archive.html",
        {
            **workspace_shell(request, viewer, "arhiiv"),
            "filters": filters,
            "refusal": refusal,
            "page": page,
            "total": paginator.count if not refusal else 0,
            "query_string": query.urlencode(),
            "counts": counts,
            "unlinked_count": counts["total"] - counts["linked"],
            "years": _archive_years(viewer),
            # Whether the corpus can be searched by what the letters *say*.
            # Where no letter's text has been read the page says so instead of
            # offering a body search that would return nothing and read as
            # "Koda never wrote that".
            "body_search_available": counts["with_body"] > 0,
        },
    )


@require_safe
@login_required
def embedded_block(request: HttpRequest) -> HttpResponse:
    """The Arvamused section's results, for the Teemad page's live search.

    `login_required` and nothing else, matching the two tabs above: the block
    reads exactly what they read, through the same selectors, for the same
    viewer. It is deliberately *not* `require_archive_reader` — the section
    resolves an archive request it may not serve down to Saadetud rather than
    refusing, because this fragment answers a box on somebody else's page
    (``app/submissions/embedded.py``).

    ``HX-Push-Url`` carries the *Teemad* address the answer belongs to, never
    this route's own. The section is part of a page, and after a live search the
    browser must be holding a URL somebody can paste: what is on screen, what
    the address bar says and what a colleague receives are one thing, and
    without this header the third of those silently lags the first two.

    Pushed rather than replaced, matching the register's own live search, so
    Back steps through an opinion search exactly as it steps through a register
    one. htmx does the pushing and therefore keeps its own history snapshot in
    step; composing the address here rather than in the browser keeps one
    definition of what the page's state is (``embedded.page_url``).
    """
    response = render(
        request, "submissions/partials/embedded_results.html", embedded_context(request)
    )
    response["HX-Push-Url"] = page_url(request.GET)
    return response


def _archive_years(viewer: Any) -> list[int]:
    """Years the visible archive actually covers, newest first.

    Read through ``visible_archive`` rather than the model manager, so a reader
    who may not open the archive cannot learn its date range from a filter
    control.
    """
    values = (
        visible_archive(viewer)
        .exclude(source_year__isnull=True)
        # `.order_by()` is load-bearing, not tidying: Django adds a DISTINCT
        # query's ordering expressions to its SELECT, and the projection orders
        # by `document_date`, `created_at` and the primary key. Without it every
        # letter is its own row and one year is offered once per letter. The
        # output order is this function's own, below.
        .order_by()
        .values_list("source_year", flat=True)
        .distinct()
    )
    return sorted((year for year in values if year is not None), reverse=True)


#: The states the «Saadetud arvamused» Olek filter offers (KO 10.12.2026): Saadetud first,
#: the default, then Koostamisel. Tagasi võetud and Asendatud do not happen in practice,
#: so they are not offered; a link that already names one still filters by it. A deleted
#: opinion (`REGISTERED_IN_ERROR`) is in no list at all.
OFFERED_STATUSES = (SubmissionStatus.SENT, SubmissionStatus.DRAFT)


def status_options(current: str | None) -> list[tuple[str, str]]:
    offered = [(status.value, status.label) for status in OFFERED_STATUSES]
    chosen = (current or "").strip().upper()
    if chosen in SubmissionStatus.values and chosen not in {v for v, _ in offered}:
        offered.append((chosen, SubmissionStatus(chosen).label))
    return offered

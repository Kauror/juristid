"""The Teema's history: the next slice of the chronology, «Kõik muudatused», who
else has the page open, and correcting an entry in its row.

The history is read in slices with a bounded offset, and a corrected entry
answers with its own row.

Out of `app/matters/views.py`, which was split by page. What the parts of
the Teema page share comes from `app/matters/matter_page_support.py` and what
every page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import (
    HttpRequest,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.provenance import source_actor_label
from app.audit.visibility import (
    READER_LINE_EVENT_TYPES,
    change_log_event_types,
    scope_change_events,
)
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.request_params import bounded_int
from app.matters import (
    presence,
)
from app.matters.change_lines import word_for_reader
from app.matters.entry_enums import EntryKind
from app.matters.forms import (
    DatedEntryEditForm,
    EntryEditForm,
    OtherEntryEditForm,
)
from app.matters.matter_page_support import (
    _row_saved,
    _timeline_filter,
)
from app.matters.models import (
    Entry,
    Matter,
)
from app.matters.services import (
    EntryEditConflict,
    edit_entry,
    entry_revision_token,
)
from app.matters.timeline import (
    entry_completes_a_step,
    entry_opening,
    entry_plain_text,
    matter_timeline,
)
from app.matters.view_support import (
    TIMELINE_PAGE_SIZE,
    get_visible_matter,
)


@require_safe
@login_required
def timeline_page(request: HttpRequest, pk: Any) -> HttpResponse:
    """Load the next slice of chronology without reloading the page."""
    matter = get_visible_matter(request, pk)
    # Bounded, not only non-negative: `?nihe=999999999999` was a `bigint out of
    # range` in the SQL `OFFSET` (ENG-046). Past the end is the first slice,
    # as any other unreadable offset is.
    offset = bounded_int(request.GET.get("nihe"), default=0)

    only = _timeline_filter(request)
    items, has_more = matter_timeline(
        matter=matter, user=request.user, limit=TIMELINE_PAGE_SIZE, offset=offset, only=only
    )
    return render(
        request,
        "matters/partials/timeline_items.html",
        {
            "matter": matter,
            "timeline_items": items,
            "timeline_has_more": has_more,
            "next_offset": offset + TIMELINE_PAGE_SIZE,
            "timeline_only": only,
        },
    )


#: How many technical change rows `Kõik muudatused` shows at a time.
#:
#: Larger than the chronology's page, because this is a log somebody scans for a
#: particular write rather than a history they read — and every row is one line.
CHANGE_LOG_PAGE_SIZE = 100

#: The furthest `?nihe=` this page will honour, and the reason it has a ceiling
#: at all.
#:
#: `OFFSET` is a 64-bit signed integer in PostgreSQL, and `?nihe=` arrives as
#: text from a URL somebody can type. Handing `2**63` straight to a slice earns a
#: `DataError` from the driver and an HTTP 500 from a read-only audit page —
#: a malformed query string is a bad request, not a server fault.
#:
#: A *clamp* rather than a rejection, because there is nothing on the far side
#: of this number for anybody: a million rows is beyond the longest history this
#: product will hold by two orders of magnitude, and a reader who reached the end
#: of the log by pressing «Näita varasemaid» can never arrive here. Clamping
#: shows the last honourable page; refusing would show an error to somebody who
#: mistyped a digit.
CHANGE_LOG_MAX_OFFSET = 1_000_000


def _change_log_offset(raw: Any) -> int:
    """`?nihe=` as a number this page can put in a SQL `OFFSET`.

    Text that is not a number, a negative number and a number past
    :data:`CHANGE_LOG_MAX_OFFSET` all resolve to a page that exists. Nothing
    here raises, because every one of those is a URL a person can type and none
    of them is a fault of the server's.
    """
    try:
        offset = int(raw)
    except (TypeError, ValueError):
        return 0
    return min(max(0, offset), CHANGE_LOG_MAX_OFFSET)


#: How a closure-reason change names a successor this reader may not open: that
#: the work continues elsewhere, never where (LK-01, AUTH-003).
HIDDEN_SUCCESSOR = "jätkub teise teema all"


def closure_reason_change_line(event: ChangeEvent, user: Any) -> str:
    """`MATTER_CLOSURE_REASON_CHANGED` as one line of `Kõik muudatused`.

    Built from what the event recorded — the reason before and after, each in
    `Lõpeta teema`'s words, and each side's successor — and never from its
    summary or its source's words, which may name a successor. A successor is
    named («jätkub teemas 2099_7», or by its title when it has no reference yet)
    only when this reader may open it, through `visible_to`, in one query for
    both sides; otherwise the line says the work continues elsewhere and
    nothing about where (docs/adr/0213 §10.9, LK-01).
    """
    from app.workflow.enums import closure_reason_label

    payload = event.payload or {}
    raw_before, raw_after = payload.get("from"), payload.get("to")
    before: dict[str, Any] = raw_before if isinstance(raw_before, dict) else {}
    after: dict[str, Any] = raw_after if isinstance(raw_after, dict) else {}
    wanted = [str(side.get("successor")) for side in (before, after) if side.get("successor")]
    visible = {
        str(found.pk): found
        for found in Matter.objects.visible_to(user)
        .filter(pk__in=wanted)
        .only(
            "pk",
            "title",
            "reference_year",
            "reference_number",
            "native_reference_year",
            "native_reference_number",
        )
    }

    def side(recorded: dict[str, Any]) -> str:
        words = closure_reason_label(str(recorded.get("disposition") or "")) or "põhjuseta"
        successor_id = recorded.get("successor")
        if not successor_id:
            return words
        successor = visible.get(str(successor_id))
        if successor is None:
            return f"{words}; {HIDDEN_SUCCESSOR}"
        if successor.display_reference:
            name = successor.display_reference
        else:
            name = f"«{successor.title}»"
        return f"{words}; jätkub teemas {name}"

    return f"{side(before)} → {side(after)}"


@require_http_methods(["POST"])
@login_required
def also_open(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Praegu avatud ka: Marko»: this page is open, and who else's is (ADR 0266).

    One short sentence, or an empty one. `leht` names the open page, `lahkun` says
    it is being left. A Teema this person may not open answers 404 like every other route, so an
    entry is only ever written for, and a name only ever read by, somebody who
    may see it. Nothing is recorded in the change log.
    """
    matter = get_visible_matter(request, pk)
    page = request.POST.get("leht", "")
    if request.POST.get("lahkun"):
        presence.note_left(matter.pk, request.user, page)
        return HttpResponse(status=204)
    presence.note_open(matter.pk, request.user, page)
    return JsonResponse({"line": presence.also_open_line(matter.pk, request.user)})


@require_safe
@login_required
def matter_changes(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Kõik muudatused` — the technical change history, read-only.

    **The other half of docs/adr/0092.** `Teema käik` reads as a professional
    case history because it projects canonical acts and leaves field-level
    writes out; this is where those writes stay readable, so the primary history
    was made legible without auditability being traded away (§11).

    **Permission-safe by construction, not by filtering afterwards.**
    `scope_change_events` is applied to the queryset, so a row about a child this
    reader may not see is never in the population: it cannot be counted, cannot
    shift the pagination and cannot appear as a gap. That is the same chokepoint
    the chronology reads through, and the reason this page could be added at all
    — an audit surface that needed a new authorization story would not have been
    worth the risk of getting one wrong (AUTH-003, app/audit/visibility.py).

    **And fail-closed about which families it asks for.** `change_log_event_types`
    is an explicit vocabulary: Matter-level types somebody has classified as safe
    at Matter visibility, plus the child families `scope_change_events` knows how
    to scope. It exists because this is the first surface that wanted
    «everything», and `scope_change_events` passes an *unclassified* family
    through as Matter-level — which is right for `MATTER_CREATED` and wrong for
    `MATTER_RELATION_ADDED`, whose summary names another Matter this reader may
    be refused with a 404 (its line is built for the reader instead,
    `change_lines.word_for_reader`). Unknown therefore means absent here, not allowed, and
    a family arrives on this page when somebody classifies it rather than when
    somebody adds it (docs/adr/0092 §11).

    **No payloads and no identifiers.** When, who, which kind of change, and the
    summary the write recorded. `ChangeEvent.payload` is not rendered, no primary
    key is printed and no `operation_id` is: an operation identifier is a fact
    about how something was written, not something a lawyer has any use for.

    `SecurityAuditEvent` is a different record with different readers and is not
    reachable from here (master specification 16.5).
    """
    matter = get_visible_matter(request, pk)
    offset = _change_log_offset(request.GET.get("nihe", 0))

    # **The database does the skipping.** The queryset is sliced to this window
    # and no other, so page four costs four hundred rows less than it used to:
    # the previous spelling fetched `offset + 101` rows and threw the first
    # `offset` of them away in Python, which made the tenth page ten times the
    # work of the first for the same hundred lines on screen.
    #
    # One row past the page, and that row is the whole of `has_more` — a second
    # `COUNT(*)` over a scoped population to answer a yes/no question is a query
    # this page does not need (`timeline_page` pages the chronology the same way).
    page = list(
        scope_change_events(
            ChangeEvent.objects.filter(
                matter=matter,
                event_type__in=change_log_event_types() | READER_LINE_EVENT_TYPES,
            ),
            request.user,
        )
        .select_related("actor")
        .order_by("-occurred_at", "-created_at", "-id")[offset : offset + CHANGE_LOG_PAGE_SIZE + 1]
    )
    has_more = len(page) > CHANGE_LOG_PAGE_SIZE
    del page[CHANGE_LOG_PAGE_SIZE:]
    for row in page:
        # Who wrote it when no person did: the Lovable synchronisation, read
        # off the run's provenance on the row (LS-03); a person's row and a
        # system row without provenance read as before.
        row.source_actor = (  # type: ignore[attr-defined]
            "" if row.actor_id else source_actor_label(row.payload)
        )
        if row.event_type == ChangeEventType.MATTER_CLOSURE_REASON_CHANGED:
            # In memory only, never saved: the line this reader may be shown.
            row.summary = closure_reason_change_line(row, request.user)
    word_for_reader(page, request.user)
    return render(
        request,
        "matters/matter_changes.html",
        {
            "matter": matter,
            "changes": page,
            "has_more": has_more,
            "offset": offset,
            "next_offset": min(offset + CHANGE_LOG_PAGE_SIZE, CHANGE_LOG_MAX_OFFSET),
            "previous_offset": max(0, offset - CHANGE_LOG_PAGE_SIZE),
        },
    )


#: How `Tühista` asks for the row back in its read state.
#:
#: Named once and handed to the template as `entry_read_query`, rather than
#: spelled in both places. The view reads the parameter and the button writes
#: it, and a query string written twice is two places for one of them to be
#: changed alone — after which the cancel button silently reopens the editor
#: instead of leaving it.
ENTRY_READ_PARAM = "vaade"
ENTRY_READ_VALUE = "lugemine"
ENTRY_READ_QUERY = f"?{ENTRY_READ_PARAM}={ENTRY_READ_VALUE}"


def _entry_edit_form(entry: Entry, data: Any = None) -> EntryEditForm:
    """One entry's edit form, with ids nothing else on the page can share.

    Field *names* stay `body` and `revision` — the POST handler and its tests
    read one spelling — while the ids, and the `<label for>` that follows them,
    are per row. Two rows in edit mode at once is an ordinary thing to do on a
    page whose whole subject is a list, and two elements sharing an id is enough
    to make a label reach the wrong box (`workspace_attachments` in
    `app/matters/form_fields.py` names the same defect, on the same page).
    """
    auto_id = f"id_sissekanne_{entry.pk}_%s"
    # A `Muu` entry corrects its link with its description (docs/adr/0097,
    # amendment of 2026-10-15); `Muu` and `Kohtumine` also their day (QA-04,
    # R4-01); every other kind keeps the body-only form.
    form_class: type[EntryEditForm] = EntryEditForm
    if entry.kind == EntryKind.OTHER:
        form_class = OtherEntryEditForm
    elif entry.kind == EntryKind.MEETING:
        form_class = DatedEntryEditForm
    if data is not None:
        return form_class(data, auto_id=auto_id)
    initial: dict[str, Any] = {"body": entry.body, "revision": entry_revision_token(entry)}
    if form_class is OtherEntryEditForm:
        initial["url"] = entry.url
    if issubclass(form_class, DatedEntryEditForm):
        initial["occurred_on"] = timezone.localdate(entry.occurred_at)
    return form_class(initial=initial, auto_id=auto_id)


def _entry_for_correction(request: HttpRequest, matter: Matter, entry_id: Any) -> Entry:
    """The entry this request is allowed to correct, or a 404.

    Scoped through the child's own `visible_to` and not fetched by id off the
    Matter, exactly as `update_engagement_view` does it: an entry may carry a
    stricter visibility override than its parent, and reading it any other way
    would bypass that. A restricted entry inside a Matter somebody may see is
    therefore indistinguishable here from an entry that does not exist, which is
    the contract the rest of the product keeps (AUTH-003).
    """
    return get_object_or_404(
        Entry.objects.visible_to(request.user).filter(matter=matter), pk=entry_id
    )


def _entry_row(
    request: HttpRequest,
    matter: Matter,
    entry: Entry,
    *,
    form: EntryEditForm | None = None,
    error: str = "",
    conflict: Entry | None = None,
    status: int = 200,
) -> HttpResponse:
    """The corrected entry back in place, or the form that could not save.

    One renderer for both, because they swap the same element: `Muuda` replaces
    the body region with the form, and every answer replaces it again — with
    the corrected text, or with the form still open and what the person typed
    still in it. The row itself, its dot, its time, its files and its next-step
    pill are never in the response, so nothing can move them.
    """
    return render(
        request,
        "matters/partials/entry_body.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, entry, status),
            "matter": matter,
            "entry": entry,
            "entry_edit_form": form,
            "entry_edit_error": error,
            "entry_conflict": conflict,
            # The `muudetud` marker lives in the meta line above this element, so
            # a correction has to reach it out of band. Rendered on every answer
            # and not only the successful one: it is idempotent, and a response
            # that left it out after a refusal would be indistinguishable from
            # one that meant to clear it.
            "entry_edit_swap_marker": True,
            "entry_read_query": ENTRY_READ_QUERY,
            # An authored row's closed line carries its first words
            # (timeline_items.html), so a correction renews them too.
            "entry_gist": (
                entry_opening(entry) if form is None and not entry_completes_a_step(entry) else None
            ),
            # A completion row's headline is this note (timeline_items.html).
            "entry_done_text": (
                entry_plain_text(entry) if form is None and entry_completes_a_step(entry) else None
            ),
        },
        status=status,
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def edit_entry_view(request: HttpRequest, pk: Any, entry_id: Any) -> HttpResponse:
    """`Muuda` — correct what an already-filed Sissekanne says.

    **Available on a closed Matter too, and that is the point.** Closure means
    no new business work: no note, no next step, no consultation, no upload,
    every one of those still refused by its own route's row lock. It has never
    meant that a fact recorded wrongly in 2023 must stay wrong. Correcting one
    creates no `Entry`, moves nothing in the chronology, reopens nothing and
    leaves `is_open`, `closed_at` and `disposition` exactly as they were —
    `edit_entry` does not so much as read them (docs/adr/0075 §12,
    tests/test_entry_correction.py).

    Behind `business_write_required` and nothing narrower. A colleague who may
    author business content may correct it; this is not an owner-only, a
    head-only or a creator-only capability, because a typo in a colleague's
    entry is the department's problem and not that colleague's alone
    (docs/adr/0042, `may_write_business_content`). A
    reader gets the decorator's 404 — the same answer the route gives for a
    Matter that does not exist, so a refusal describes no surface.

    GET opens the form; POST saves it. One route, because they are one
    interaction and the second is only reachable from the first.
    """
    matter = get_visible_matter(request, pk)
    entry = _entry_for_correction(request, matter, entry_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the box may be holding text that was never saved, and the only
        # honest way out of it is to go and fetch what the record actually says.
        # Nothing is written on this path — it is a GET, and it takes no lock.
        if request.GET.get(ENTRY_READ_PARAM) == ENTRY_READ_VALUE:
            return _entry_row(request, matter, entry)
        return _entry_row(request, matter, entry, form=_entry_edit_form(entry))

    form = _entry_edit_form(entry, request.POST)
    if not form.is_valid():
        # The form comes back bound, so what the person typed is still in the
        # box — and the entry is untouched, so nothing was lost either way.
        return _entry_row(request, matter, entry, form=form, status=400)

    day_before = entry.occurred_at
    try:
        edit_entry(
            entry=entry,
            body=form.cleaned_data["body"],
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
            # Only the `Muu` form has a link box; for every other kind `None`
            # leaves the column exactly as it is.
            url=form.cleaned_data["url"] if isinstance(form, OtherEntryEditForm) else None,
            occurred_on=(
                form.cleaned_data["occurred_on"] if isinstance(form, DatedEntryEditForm) else None
            ),
        )
    except EntryEditConflict as conflict:
        # 409, and nothing was written. The form stays open holding this
        # person's words, and the version that beat them arrives beside it to
        # read — neither is chosen for them. The hidden token is **not**
        # advanced: adopting the newer one here would be this view deciding that
        # the next submit may overwrite what the other writer saved, which is
        # the defect with one more step in it (`_note_conflict`, QA-09).
        return _entry_row(
            request,
            matter,
            entry,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        return _entry_row(request, matter, entry, form=form, error=str(error), status=400)

    entry.refresh_from_db()
    response = _entry_row(request, matter, entry)
    if entry.occurred_at != day_before:
        # A corrected day moves the row in `Tegevused` (QA-04, R4-01): the row's
        # own date and place are outside this fragment, so the page is drawn
        # again with the row where its day now puts it.
        response["HX-Refresh"] = "true"
    return response

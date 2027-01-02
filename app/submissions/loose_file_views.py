"""«Failid teemata»: Koda's files that belong to no Teema yet (docs/adr/0289).

The third list of the Arvamused workspace, beside «Arhiivikirjad»: search it,
open a file, and tie one or several to a Teema. It is offered while there are
such files; everybody who reads business content reads it, and everybody who
writes business content may tie.

Every Teema here comes through `Matter.objects.visible_to`, and a file somebody
tied to a Teema this reader may not open is not on their list at all.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.db.models.functions import ExtractYear
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    QueryDict,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from app.accounts import shared_gate
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.authorization import may_read_business_content, may_write_business_content
from app.core.client_ip import client_ip
from app.core.decorators import business_write_required, viewer_for
from app.core.errors import DomainError
from app.core.http import content_disposition, head_response, is_head
from app.documents import file_scan, inline, loose_files
from app.documents.loose_models import LooseFile
from app.documents.services import evidence_storage
from app.search.services import clean_query, search_matters
from app.submissions.workspace import PAGE_SIZE
from app.submissions.workspace_views import LOOSE_TAB, workspace_shell

#: How many Teemad «Seo teemaga» offers for what was typed, and from how many letters.
TEEMA_LIMIT = 8
TEEMA_MIN_CHARACTERS = 2
#: One save. A page holds `PAGE_SIZE` rows, so a person never gets near it.
MOST_AT_ONCE = 200

NONE_TICKED = "Vali enne vähemalt üks fail."
NO_SUCH_TEEMA = "Teemat ei leitud."
TAKEN = "Fail oli vahepeal juba teemaga seotud."


def _require_reader(user: Any) -> None:
    if not may_read_business_content(user):
        raise PermissionDenied("Need failid on äriandmed: haldur näeb neid ainult hädaligipääsuga.")


@require_safe
@login_required
def loose_list(request: HttpRequest) -> HttpResponse:
    """The list: without a Teema by default, and the tied ones under «Seotud»."""
    viewer = viewer_for(request)
    _require_reader(viewer)
    visible = LooseFile.objects.visible_to(viewer)
    tied = request.GET.get("seotud") == "jah"
    term = clean_query(request.GET.get("q", ""))
    year = request.GET.get("aasta", "").strip()
    folder = request.GET.get("kaust", "").replace("\x00", "")

    rows: QuerySet[LooseFile] = visible.on_a_teema() if tied else visible.without_teema()
    if term:
        rows = loose_files.search(rows, term)
    if year.isdecimal() and len(year) == 4:
        rows = rows.filter(document_date__year=int(year))
    elif year == "teadmata":
        rows = rows.filter(document_date=None)
    # The whole folder and nothing else, so that «all on this page» can be tied at once;
    # the search also finds files that only mention its words.
    folders = list(
        rows.exclude(source_folder="")
        .order_by("source_folder")
        .values_list("source_folder", flat=True)
        .distinct()
    )
    if folder:
        rows = rows.filter(source_folder=folder)
    page = Paginator(
        rows.select_related("document__matter").defer(
            "body", "search_words", "search_estonian", "search_simple"
        ),
        PAGE_SIZE,
    ).get_page(request.GET.get("leht"))

    query = request.GET.copy()
    query.pop("leht", None)
    return render(
        request,
        "submissions/loose_files.html",
        {
            **workspace_shell(request, viewer, LOOSE_TAB),
            "page": page,
            "tied": tied,
            "term": term,
            "year": year,
            "folder": folder,
            "folders": folders,
            "years": [
                found
                for found in visible.annotate(found=ExtractYear("document_date"))
                .order_by("-found")
                .values_list("found", flat=True)
                .distinct()
                if found
            ],
            "tied_total": visible.on_a_teema().count(),
            "query_string": query.urlencode(),
            "may_tie": may_write_business_content(viewer) and not tied,
        },
    )


@require_safe
@login_required
def loose_detail(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """One file: its text, where it came from, and the Teema it goes to."""
    viewer = viewer_for(request)
    _require_reader(viewer)
    file = get_object_or_404(
        LooseFile.objects.visible_to(viewer).select_related("document__matter", "tied_by"), pk=pk
    )
    may_write = may_write_business_content(viewer)
    asked = clean_query(request.GET.get("teema_q", ""))
    return render(
        request,
        "submissions/loose_file_detail.html",
        {
            "file": file,
            "matter": file.document.matter if file.document and file.is_on_a_teema else None,
            "paragraphs": [part for part in file.body.split("\n\n") if part.strip()],
            "opens_inline": inline.may_open_inline(
                filename=file.original_filename, mime_type=file.mime_type
            ),
            "may_tie": may_write and not file.is_on_a_teema,
            "may_untie": may_write and file.is_on_a_teema,
            "teema_q": asked,
            **_teema_choices(viewer, asked),
            "nav_active": "teemad",
        },
    )


@require_safe
@login_required
def loose_file(request: HttpRequest, pk: uuid.UUID) -> HttpResponseBase:
    """The file itself, on the terms an archive letter is served (docs/adr/0028)."""
    viewer = viewer_for(request)
    _require_reader(viewer)
    file = get_object_or_404(LooseFile.objects.visible_to(viewer).defer("body"), pk=pk)
    if file_scan.is_locked_content(file.sha256):
        if not is_head(request):
            _record(request, file, succeeded=False, outcome="locked_by_virus_check")
            messages.error(request, file_scan.LOCKED_FILE)
        return redirect("submissions:loose_detail", pk=file.pk)

    filename = file.original_filename
    as_attachment = request.GET.get("laadi") == "alla" or not inline.may_open_inline(
        filename=filename, mime_type=file.mime_type
    )
    content_type = file.mime_type if as_attachment else inline.inline_mime_for(filename)
    storage = evidence_storage()
    response: HttpResponseBase
    if is_head(request):
        if not storage.exists(file.storage_key):
            raise Http404("Faili ei ole salvestuses.")
        response = head_response(content_type=content_type, content_length=file.size_bytes)
    else:
        try:
            handle = storage.open(file.storage_key, "rb")
        except FileNotFoundError as error:
            raise Http404("Faili ei ole salvestuses.") from error
        _record(request, file, disposition="attachment" if as_attachment else "inline")
        response = FileResponse(handle, content_type=content_type)
    if as_attachment:
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Disposition"] = content_disposition("attachment", filename)
        return response
    return inline.apply_inline_headers(response, filename=filename)


def _record(request: HttpRequest, file: LooseFile, *, succeeded: bool = True, **facts: str) -> None:
    record_security_event(
        event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
        actor=request.user,
        subject=file,
        ip_address=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
        succeeded=succeeded,
        detail=shared_gate.audit_detail(request, source="loose_file", sha256=file.sha256, **facts),
    )


# ---------------------------------------------------------------------------
# «Seo teemaga»
# ---------------------------------------------------------------------------


def _teema_choices(user: Any, asked: str) -> dict[str, Any]:
    """The Teemad for what was typed, open and closed, by the header search's own ranking."""
    if len(asked) < TEEMA_MIN_CHARACTERS:
        return {"choices": [], "asked": False}
    found = search_matters(query=asked, user=user, limit=TEEMA_LIMIT)
    return {"choices": [result.matter for result in found], "asked": True}


@login_required
@business_write_required
@require_safe
def loose_teemad(request: HttpRequest) -> HttpResponse:
    """The Teemad that match what is being typed, as buttons. Writes nothing."""
    asked = clean_query(request.GET.get("teema_q", ""))
    return render(
        request,
        "submissions/partials/loose_teema_choices.html",
        _teema_choices(request.user, asked),
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def loose_tie(request: HttpRequest) -> HttpResponse:
    """Tie the ticked files to the chosen Teema."""
    from app.matters.models import Matter

    back = _back(request)
    wanted = _uuids(request.POST.getlist("failid"))[:MOST_AT_ONCE]
    files = list(LooseFile.objects.visible_to(request.user).without_teema().filter(pk__in=wanted))
    chosen = _uuids([request.POST.get("teema", "")])
    matter = Matter.objects.visible_to(request.user).filter(pk__in=chosen).first()
    if not files:
        messages.error(request, TAKEN if wanted else NONE_TICKED)
        return redirect(back)
    if matter is None:
        messages.error(request, NO_SUCH_TEEMA)
        return redirect(back)
    try:
        result = loose_files.tie_files(files=files, matter=matter, actor=request.user)
    except DomainError as error:
        messages.error(request, str(error))
        return redirect(back)
    if not result.done:
        messages.error(request, TAKEN)
        return redirect(back)
    named = matter.display_reference or matter.title[:60]
    messages.success(
        request,
        f"Fail on seotud teemaga {named}."
        if result.done == 1
        else f"{result.done} faili on seotud teemaga {named}.",
    )
    return redirect(_back(request))


@login_required
@business_write_required
@require_http_methods(["POST"])
def loose_untie(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """Take a file off the Teema it was tied to here, back to the list."""
    file = get_object_or_404(LooseFile.objects.visible_to(request.user), pk=pk)
    try:
        loose_files.untie_file(file=file, actor=request.user)
    except DomainError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Seos on eemaldatud.")
    return redirect("submissions:loose_detail", pk=file.pk)


def _uuids(values: list[str]) -> list[uuid.UUID]:
    found = []
    for value in values:
        try:
            found.append(uuid.UUID(value))
        except ValueError:
            continue
    return found


def _back(request: HttpRequest) -> str:
    """The list as it was narrowed, or the one file's page. Never an address from the form."""
    single = _uuids([request.POST.get("fail", "")])
    if single:
        return reverse("submissions:loose_detail", args=[single[0]])
    narrowed = QueryDict(request.POST.get("paring", "")[:4000])
    kept = QueryDict(mutable=True)
    for name in ("q", "aasta", "leht"):
        if narrowed.get(name):
            kept[name] = narrowed[name]
    # A folder just emptied would be an empty page; the whole list comes instead.
    folder = narrowed.get("kaust")
    if folder and LooseFile.objects.without_teema().filter(source_folder=folder).exists():
        kept["kaust"] = folder
    address = reverse("submissions:loose_files")
    return f"{address}?{kept.urlencode()}" if kept else address

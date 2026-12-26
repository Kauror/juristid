"""Document creation, evidence upload and authorized download.

The download route is the authorization boundary. Storage URLs are never handed
to the browser: a signed blob link would outlive the permission that produced it
and would bypass the audit record entirely (master specification 15.6, 5.2).

**The bytes are opened before the audit event is written.** A DOCUMENT_DOWNLOADED
row is a claim that somebody received a file, and it is the row an investigation
would later rely on. Writing it and only then discovering the stored object is
gone produces a security log that records a delivery which never happened, on
top of a traceback for the reader. Both routes therefore open the handle first
and, if the object is missing, record the attempt as *failed* and answer 404 —
the integrity problem goes to the log and to `check_evidence_integrity`, which
is where an operator can act on it.

**A HEAD is not a download.** It passes the same door and gets the same status
and headers, `Content-Length` from the recorded size, but the file is never
opened and no DOCUMENT_DOWNLOADED row is written (`app.core.http.head_response`,
QA-07, 2026-11-05).
"""

from __future__ import annotations

import logging
import posixpath
import uuid
from dataclasses import dataclass
from typing import Any

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_http_methods, require_safe

from app.accounts import shared_gate
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.authorization import may_write_business_content
from app.core.client_ip import client_ip
from app.core.decorators import business_write_required, viewer_for
from app.core.errors import DomainError
from app.core.http import content_disposition, head_response, is_head
from app.core.middleware import NO_STORE
from app.documents import file_scan, inline
from app.documents.containers import is_signed_container_version, served_file
from app.documents.email_intake import attachments_of, left_out_parts, parent_email_of
from app.documents.enums import DerivativeKind, DerivativeStatus, DocumentRole
from app.documents.extraction.orchestrator import derivative_storage
from app.documents.models import Document, DocumentDerivative, DocumentVersion
from app.documents.preview import build_preview
from app.documents.services import (
    DOCUMENT_REMOVED_MESSAGE,
    DocumentFormAlreadySaved,
    add_version_on_open_matter,
    capture_evidence_on_open_matter,
    change_document_role,
    evidence_storage,
    new_version_refusal,
    offered_document_roles,
    opinion_evidence_statuses,
    removal_refusal,
    remove_document,
    rename_document,
    role_change_refusal,
)
from app.documents.uploads import UPLOAD_ACCEPT, read_upload
from app.matters.view_support import get_visible_matter

logger = logging.getLogger(__name__)


#: «Muuda dokumenti» on the document's page is a closed disclosure; this query
#: parameter opens it, on the one form a refusal came from. A refused correction
#: lands back with the disclosure open and the message above it, so the reader
#: does not have to find a form the page folded away (Dokumendid round,
#: 2026-10-26). Values are fixed; anything else opens nothing.
MANAGE_PARAM = "muuda"
MANAGE_FORMS = ("versioon", "pealkiri", "liik", "eemalda")


#: Owner, 22.12.2026.
DOCUMENT_ALREADY_REMOVED = "See dokument on vahepeal eemaldatud."


def _document_to_change(request: HttpRequest, pk: Any) -> Any:
    """The document a form was sent for, or the answer when it is gone meanwhile.

    A colleague who removed the file while this page was open left its reader
    with «Lehte ei leitud» (UI test 22.12.2026, P6-010). Said only about a file
    the reader could read until it was removed; anything else is a 404.
    """
    document = Document.objects.visible_to(request.user).filter(pk=pk).first()
    if document is not None:
        return document
    removed = Document.objects.removed_for(request.user).filter(pk=pk).first()
    if removed is None:
        raise Http404
    messages.error(request, DOCUMENT_ALREADY_REMOVED)
    return redirect("matters:matter_documents", pk=removed.matter_id)


def _back_to_manage(document: Any, form: str) -> HttpResponse:
    """The document's page with «Muuda dokumenti» open on ``form``.

    No `#fragment`: the message saying *why* the save was refused renders above
    the page heading, and scrolling the disclosure to the top of the window
    scrolled that message out of sight (review of #554). The disclosure sits
    right under the heading, so the top of the page shows both.
    """
    url = reverse("documents:document_detail", kwargs={"pk": document.pk})
    return redirect(f"{url}?{MANAGE_PARAM}={form}")


def _open_evidence(request: HttpRequest, version: DocumentVersion, *, disposition: str) -> Any:
    """The stored bytes, or a 404 and an honest audit row.

    A committed DocumentVersion whose object is missing is the integrity failure
    this whole subsystem is built to prevent, so it is logged at error level with
    the identifiers an operator needs — version id and storage key, never the
    filename, which in this corpus is frequently the confidential part.

    The reader gets 404. It is the same answer this route already gives for a
    document they may not see, which is deliberate: the alternatives are a 500
    with a traceback, or a page that distinguishes "missing from storage" from
    "not yours" for anybody probing UUIDs.
    """
    try:
        return evidence_storage().open(version.storage_key, "rb")
    except FileNotFoundError:
        logger.error(
            "evidence object missing version=%s storage_key=%s sha256=%s",
            version.pk,
            version.storage_key,
            version.sha256,
        )
        record_security_event(
            event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
            actor=request.user if request.user.is_authenticated else None,
            subject=version,
            ip_address=client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
            succeeded=False,
            detail=shared_gate.audit_detail(
                request,
                document=str(version.document_id),
                matter=str(version.document.matter_id),
                sha256=version.sha256,
                disposition=disposition,
                outcome="evidence_object_missing",
            ),
        )
        raise Http404("Selle versiooni faili ei leitud hoidlast.") from None


#: Said on the document's page in place of the file buttons.
LOCKED_FILE = file_scan.LOCKED_FILE


def _locked(request: HttpRequest, version: DocumentVersion) -> HttpResponse:
    """A file the virus check holds back: no bytes, and the page that says why (docs/adr/0270).

    A redirect to the document's page rather than an error page, because the links to a file
    are everywhere and the document's page carries the sentence. A refused GET is recorded,
    like every other attempt on evidence; a HEAD is not (QA-07).
    """
    if not is_head(request):
        record_security_event(
            event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
            actor=request.user if request.user.is_authenticated else None,
            subject=version,
            ip_address=client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
            succeeded=False,
            detail=shared_gate.audit_detail(
                request,
                document=str(version.document_id),
                matter=str(version.document.matter_id),
                sha256=version.sha256,
                outcome="locked_by_virus_check",
            ),
        )
    if version.document.versions.filter(version_number__gt=version.version_number).exists():
        # An earlier version: the page it lands on is about the newest one.
        messages.error(request, LOCKED_FILE)
    return redirect("documents:document_detail", pk=version.document_id)


def _head_of_evidence(version: DocumentVersion, *, content_type: str) -> HttpResponse:
    """HEAD on a stored version: GET's status and headers, nothing read, nothing audited.

    Whether the object is there is asked of the storage's directory entry, not
    by opening it, so a missing object is the same 404 a GET gives — logged at
    error level for the operator, but with no audit row: a HEAD is not a
    delivery, attempted or made (QA-07). The length is the recorded size.
    """
    if not evidence_storage().exists(version.storage_key):
        logger.error(
            "evidence object missing version=%s storage_key=%s sha256=%s method=HEAD",
            version.pk,
            version.storage_key,
            version.sha256,
        )
        raise Http404("Selle versiooni faili ei leitud hoidlast.")
    return head_response(content_type=content_type, content_length=version.size_bytes)


class DocumentUploadForm(forms.Form):
    title = forms.CharField(label="Pealkiri", max_length=400, required=False)
    role = forms.ChoiceField(
        label="Roll", choices=DocumentRole.choices, initial=DocumentRole.INCOMING_AUTHORITY
    )
    # An empty file is let through the form on purpose, so that `read_upload`
    # refuses it with its own sentence. The form's default refusal was folded
    # into «Vali fail ja roll.», which told somebody who had chosen both to
    # choose them (ENG-089). One rule, in the validator every path shares. The
    # two templates posting here write their own `<input>`, with the same
    # `accept` this widget carries (docs/adr/0125).
    upload = forms.FileField(
        label="Fail",
        allow_empty_file=True,
        widget=forms.ClearableFileInput(attrs={"accept": UPLOAD_ACCEPT}),
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def upload_evidence(request: HttpRequest, matter_id: Any) -> HttpResponse:
    """Create a logical document and capture its first immutable version.

    Lands on Dokumendid, which is where the upload panel is — unless the caller
    says it started somewhere else. `Koja arvamus` in the facts rail posts here
    too, and bouncing somebody to the file list because they attached the
    Chamber's opinion while reading the Teema page loses their place.

    `tagasi` is a fixed word and never a URL. A `next` the browser supplies is
    an open redirect until it has been validated; one literal value cannot be
    one, and there is nothing here to get wrong later.
    """
    matter = get_visible_matter(request, matter_id)
    back = _after_upload(request, matter)
    form = DocumentUploadForm(request.POST, request.FILES)

    if not form.is_valid():
        messages.error(request, upload_refusal(form))
        return back

    try:
        once_token = posted_once_token(request)
        upload = read_upload(form.cleaned_data["upload"])
        # Through the interactive use case, which asks under the Matter's own
        # row lock whether the file is still open. The panel this posted from
        # is not rendered on a closed Matter, and that decides nothing: a
        # browser holding the page from before the closure still has it
        # (app/documents/services.py).
        saved = capture_evidence_on_open_matter(
            matter=matter,
            title=form.cleaned_data["title"].strip() or upload.filename,
            role=form.cleaned_data["role"],
            content=upload.body,
            original_filename=upload.filename,
            mime_type=upload.mime_type,
            actor=request.user,
            # One drawn form, one Document: a replayed or retried POST lands
            # here on the page that already lists the first one.
            once_token=once_token,
        )
        # «Dokument», not «Tõend»: most uploads here are plain documents (L-164).
        messages.success(request, "Dokument on salvestatud.")
        twin = same_file_on_matter(saved, reader=request.user)
        if twin is not None:
            messages.warning(request, same_file_notice(twin))
        elif (namesake := same_name_on_matter(saved, reader=request.user)) is not None:
            messages.warning(
                request,
                f"Sellel teemal on juba sama nimega dokument: «{namesake.title}». "
                "Kui see on uus versioon, lisa see olemasoleva dokumendi juurde.",
            )
    except DocumentFormAlreadySaved as replay:
        messages.info(request, str(replay))
    except DomainError as error:
        messages.error(request, str(error))

    return back


#: A form that came without its file: none was chosen, or the upload broke off
#: before the file arrived (audit FUNB-10). Not «Vali fail ja roll.»: the role
#: was chosen, and the person may well have chosen the file too.
NO_FILE_ARRIVED = "Faili ei saabunud: üleslaadimine võis katkeda. Vali fail ja proovi uuesti."


def upload_refusal(form: forms.Form) -> str:
    """The one sentence for an invalid upload form, naming what is actually missing."""
    missing_file = "upload" in form.errors
    missing_role = "role" in form.errors
    if missing_file and not missing_role:
        return NO_FILE_ARRIVED
    if missing_role and not missing_file:
        return "Vali roll."
    if not missing_file and not missing_role and "title" in form.errors:
        return str(form.errors["title"][0])
    return "Vali fail ja roll."


def same_file_on_matter(document: Document, *, reader: Any) -> Document | None:
    """Another document on the same Teema holding exactly these bytes, if the reader sees one.

    Audit FUNB-09: the same file uploaded twice used to be saved twice without a
    word. Both are kept — two uploads may be deliberate (a letter and its
    annex) — but the person is told. A document the reader may not see is not
    named, or even hinted at.
    """
    version = document.current_version
    if version is None:
        return None
    return (
        Document.objects.visible_to(reader)
        .filter(matter_id=document.matter_id, versions__sha256=version.sha256)
        .exclude(pk=document.pk)
        .order_by("created_at")
        .distinct()
        .first()
    )


def same_name_on_matter(document: Document, *, reader: Any) -> Document | None:
    """Another visible document on the Teema with the same title (L-271)."""
    return (
        Document.objects.visible_to(reader)
        .filter(matter_id=document.matter_id, title__iexact=document.title)
        .exclude(pk=document.pk)
        .order_by("created_at")
        .first()
    )


def same_file_notice(twin: Document) -> str:
    return (
        f"Sama fail on sellel teemal juba olemas: «{twin.title}». "
        "Salvestati teine koopia; vajadusel kustuta üks neist."
    )


def posted_once_token(request: HttpRequest) -> Any:
    """The drawn form's `salvestus` token, ``None`` when absent, a refusal when garbled."""
    raw = (request.POST.get("salvestus") or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as error:
        raise DomainError("Vigane valik.") from error


def _after_upload(request: HttpRequest, matter: Any) -> HttpResponse:
    """Where an upload returns to, from a closed vocabulary of two."""
    if request.POST.get("tagasi") == "teema":
        return redirect("matters:matter_detail", pk=matter.pk)
    return redirect("matters:matter_documents", pk=matter.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_version(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Lisa uus versioon` — the corrected file, as this document's next version.

    Bytes never change: the new file is a new immutable `DocumentVersion`, it
    becomes the current one, and every earlier version stays in the history on
    the page this returns to — the document's own, where the control is
    (docs/adr/0120, UQ-12).
    """
    document = _document_to_change(request, pk)
    if isinstance(document, HttpResponse):
        return document
    form = DocumentUploadForm(request.POST, request.FILES)
    form.fields["title"].required = False
    form.fields["role"].required = False

    if not form.is_valid() and "upload" in form.errors:
        messages.error(request, "Vali fail.")
        return _back_to_manage(document, "versioon")

    try:
        once_token = posted_once_token(request)
        upload = read_upload(request.FILES.get("upload"))
        add_version_on_open_matter(
            document=document,
            content=upload.body,
            original_filename=upload.filename,
            mime_type=upload.mime_type,
            uploaded_by=request.user,
            once_token=once_token,
        )
        messages.success(request, "Uus versioon on salvestatud.")
    except DocumentFormAlreadySaved as replay:
        messages.info(request, str(replay))
    except DomainError as error:
        messages.error(request, str(error))
        return _back_to_manage(document, "versioon")

    return redirect("documents:document_detail", pk=document.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def change_role(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Muuda liiki` — reclassify a file; its bytes and versions stay as they are.

    The vocabulary and every refusal are `change_document_role`'s, asked under
    the Matter's and the document's locks (docs/adr/0120, UQ-12).
    """
    document = _document_to_change(request, pk)
    if isinstance(document, HttpResponse):
        return document
    try:
        change_document_role(
            document=document, role=request.POST.get("role", ""), actor=request.user
        )
        messages.success(request, "Dokumendi liik on muudetud.")
    except DomainError as error:
        messages.error(request, str(error))
        return _back_to_manage(document, "liik")
    return redirect("documents:document_detail", pk=document.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def rename(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Muuda` — the document's display title; its files and versions stay as they are.

    The title rules and every refusal are `rename_document`'s, asked under the
    Matter's and the document's locks. Posted from a Dokumendid row
    (``tagasi=dokumendid``) it lands back on that list; from the document's
    own page it lands there. Nothing else in the POST chooses a destination.
    """
    document = _document_to_change(request, pk)
    if isinstance(document, HttpResponse):
        return document
    try:
        rename_document(document=document, title=request.POST.get("title", ""), actor=request.user)
        messages.success(request, "Dokumendi pealkiri on muudetud.")
    except DomainError as error:
        messages.error(request, str(error))
        if request.POST.get("tagasi") != "dokumendid":
            return _back_to_manage(document, "pealkiri")
    if request.POST.get("tagasi") == "dokumendid":
        return redirect("matters:matter_documents", pk=document.matter_id)
    return redirect("documents:document_detail", pk=document.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def remove(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Eemalda dokument` — a mistaken upload comes off the Matter.

    POST only, behind the confirmation on the document's page. Refused with the
    service's own sentence — an opinion's letter, a legal hold, a closed Matter
    — back on that page; done, it lands on Dokumendid, which no longer lists the
    file (`remove_document`, docs/adr/0120). A second press from a stale tab
    lands there too, told that the file is gone (`_document_to_change`).
    """
    document = _document_to_change(request, pk)
    if isinstance(document, HttpResponse):
        return document
    try:
        remove_document(document=document, actor=request.user)
    except DomainError as error:
        messages.error(request, str(error))
        return _back_to_manage(document, "eemalda")
    messages.success(request, DOCUMENT_REMOVED_MESSAGE)
    return redirect("matters:matter_documents", pk=document.matter_id)


# GET and HEAD only, outermost: a read-only route onto stored bytes answers no other
# method. Without it, OPTIONS (which CSRF does not guard) or any other verb served
# the file and wrote a DOCUMENT_DOWNLOADED row as if it had been a GET. A HEAD makes
# every check a GET makes and answers its headers, but reads and audits nothing
# (`_head_of_evidence`, QA-07).
@require_safe
@login_required
def download(request: HttpRequest, pk: Any) -> HttpResponseBase:
    """Stream one evidence version to a user entitled to read it.

    The queryset is filtered through the document's visibility, so a restricted
    document 404s for anyone outside its Matter rather than 403ing — the same
    reason the Matter route does.
    """
    viewer = viewer_for(request)
    version = get_object_or_404(
        DocumentVersion.objects.filter(
            document__in=Document.objects.visible_to(viewer)
        ).select_related("document"),
        pk=pk,
    )
    if file_scan.is_locked(version):
        return _locked(request, version)

    filename, mime_type = served_file(version)
    if is_head(request):
        return _attachment_headers(_head_of_evidence(version, content_type=mime_type), filename)

    handle = _open_evidence(request, version, disposition="attachment")

    record_security_event(
        event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
        # The persona if one was selected, and nobody otherwise. `audit_detail`
        # records how the reader got in beside it, so a row from a shared-gate
        # session never reads as an individual having signed for the file.
        actor=request.user if request.user.is_authenticated else None,
        subject=version,
        ip_address=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
        detail=shared_gate.audit_detail(
            request,
            document=str(version.document_id),
            matter=str(version.document.matter_id),
            sha256=version.sha256,
            disposition="attachment",
        ),
    )

    response = FileResponse(
        handle,
        content_type=mime_type,
        # Always an attachment. Untrusted HTML or SVG rendered inline would run
        # in the application's own origin.
        as_attachment=True,
        filename=filename,
    )
    return _attachment_headers(response, filename)


def _attachment_headers(response: HttpResponseBase, filename: str) -> HttpResponseBase:
    """The download's own headers, for its GET and its HEAD alike."""
    response["X-Content-Type-Options"] = "nosniff"
    # Set explicitly rather than left to `FileResponse`, because the filename
    # also has to be safe: an upload's name is whatever the multipart part
    # claimed, quotes and directory separators included (app/core/http.py).
    response["Content-Disposition"] = content_disposition("attachment", filename)
    return response


@require_safe
@login_required
def open_inline(request: HttpRequest, pk: Any) -> HttpResponseBase:
    """Render one stored file in the browser, when that is safe.

    The same authorized queryset as `download`, so an unreadable document is a
    404 here exactly as it is there — a second route onto the same bytes must
    not be a second answer about who may have them.

    Safety is decided by `app/documents/inline.py`, which requires the extension
    and the stored MIME type to agree. Anything it declines redirects to the
    download route rather than erroring: the reader asked to see a file, and
    "here it is, saved instead" is a better answer than a stack trace.

    The response claims *our* MIME type, never the uploaded one.
    """
    viewer = viewer_for(request)
    version = get_object_or_404(
        DocumentVersion.objects.filter(
            document__in=Document.objects.visible_to(viewer)
        ).select_related("document"),
        pk=pk,
    )

    if file_scan.is_locked(version):
        return _locked(request, version)

    filename, mime_type = served_file(version)
    if not inline.may_open_inline(filename=filename, mime_type=mime_type):
        return redirect("documents:download", pk=version.pk)

    content_type = inline.inline_mime_for(filename)
    if is_head(request):
        # GET's headers from the recorded size; nothing read, nothing audited (QA-07).
        head = _head_of_evidence(version, content_type=content_type)
        return inline.apply_inline_headers(head, filename=filename)

    handle = _open_evidence(request, version, disposition="inline")

    record_security_event(
        event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
        actor=request.user if request.user.is_authenticated else None,
        subject=version,
        ip_address=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
        detail=shared_gate.audit_detail(
            request,
            document=str(version.document_id),
            matter=str(version.document.matter_id),
            sha256=version.sha256,
            disposition="inline",
        ),
    )

    response = FileResponse(handle, content_type=content_type)
    return inline.apply_inline_headers(response, filename=filename)


@require_safe
@login_required
def thumbnail(request: HttpRequest, pk: Any) -> HttpResponseBase:
    """Serve a generated preview image, inline.

    Inline is safe here and only here. These bytes were produced by this process
    — decoded, resized and re-encoded through Pillow — so whatever was
    interesting about the uploaded file's structure did not survive the round
    trip. The original still goes out as an attachment, because it is somebody
    else's bytes and always will be.

    Same visibility scope as every other document route, so a restricted
    document's thumbnail 404s exactly as its download does. A preview that
    leaked where a download did not would be the more embarrassing of the two.
    """
    derivative = get_object_or_404(
        DocumentDerivative.objects.filter(
            kind=DerivativeKind.THUMBNAIL,
            status=DerivativeStatus.ACTIVE,
            version__document__in=Document.objects.visible_to(viewer_for(request)),
        ).exclude(storage_key=""),
        pk=pk,
    )

    response: HttpResponseBase
    try:
        if is_head(request):
            # The size from the directory entry, the content never opened (QA-07).
            size = derivative_storage().size(derivative.storage_key)
            response = head_response(content_type="image/png", content_length=size)
            # The line `FileResponse` writes for GET from the stored file's name.
            disposition = content_disposition_header(
                False, posixpath.basename(derivative.storage_key)
            )
            if disposition:
                response["Content-Disposition"] = disposition
        else:
            handle = derivative_storage().open(derivative.storage_key, "rb")
            response = FileResponse(handle, content_type="image/png")
    except FileNotFoundError:
        # A derivative is rebuildable, so a missing thumbnail is a gap rather
        # than an incident: it is logged for `rebuild_document_derivatives` to
        # fix and the page loses a tile. No security event — nothing was
        # delivered and nothing was meant to be.
        logger.warning("derivative object missing derivative=%s", derivative.pk)
        raise Http404("Pisipilti ei leitud.") from None

    response["X-Content-Type-Options"] = "nosniff"
    # Belt and braces: even a generated PNG is served under a policy that
    # forbids scripts, so a hypothetical polyglot has nothing to execute.
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    # `no-store`, like every response for a signed-in reader: a restricted
    # document's preview must not be redisplayed from the browser's cache after
    # sign-out (JSEC-003). It is cheap to fetch again, and it carries no
    # validator, so nothing is lost by not keeping it.
    response["Cache-Control"] = NO_STORE
    response["Pragma"] = "no-cache"
    return response


@require_safe
@login_required
def document_detail(request: HttpRequest, pk: Any) -> HttpResponse:
    """One document: its evidence, its derived preview, and the line between.

    The two are never presented as the same thing. The original is a download
    with a checksum; everything else on this page is what a parser made of it
    and says so, because a preview that looks like the source of record is the
    provenance defect this whole stage exists to avoid
    (master specification 15.3, Stage-2B brief 35, 76).

    The queryset is the same ``visible_to`` scope every other document route
    uses, so a restricted document 404s here exactly as it does everywhere else
    — and for the same reason: a 403 would confirm it exists.
    """
    document = get_object_or_404(
        Document.objects.visible_to(viewer_for(request)).select_related(
            "matter", "current_version"
        ),
        pk=pk,
    )
    version = document.current_version
    versions = list(document.versions.order_by("-version_number"))
    # **What may be corrected here, and what refuses it** (docs/adr/0120,
    # UQ-12). Only for a writer on an open Matter — the three routes refuse
    # everybody else on their own, and a control that could only fail is not
    # drawn. The opinions standing on this file are read once for all three
    # answers; each refusal is the service's own sentence, so the page says
    # exactly what the route would.
    can_correct = may_write_business_content(request.user) and document.matter.is_open
    statuses = opinion_evidence_statuses(document) if can_correct else set()
    manage = request.GET.get(MANAGE_PARAM, "")
    parent_email = (
        parent_email_of(version, viewer=viewer_for(request)) if version is not None else None
    )

    return render(
        request,
        "documents/document_detail.html",
        {
            "matter": document.matter,
            "document": document,
            "version": version,
            "versions": versions,
            "can_correct": can_correct,
            "role_choices": offered_document_roles(document.role) if can_correct else [],
            "role_refusal": role_change_refusal(document, statuses) if can_correct else "",
            # «Lisa uus versioon» saves once per drawn form (`spend_document_form`).
            "version_once_token": uuid.uuid4() if can_correct else "",
            "version_refusal": new_version_refusal(document, statuses) if can_correct else "",
            "removal_refusal": removal_refusal(document, statuses) if can_correct else "",
            # Which form of «Muuda dokumenti» to open on arrival — a refused
            # correction's own, or none (`MANAGE_PARAM`).
            "open_manage": manage if can_correct and manage in MANAGE_FORMS else "",
            # «PDF», «DOCX» — what the file is, for the heading's one line.
            "file_kind": (
                inline.extension_of(version.original_filename).lstrip(".").upper()
                if version is not None
                else ""
            ),
            "preview": build_preview(version) if version is not None else None,
            # Provenance in both directions: what this file arrived inside, and
            # what arrived inside it.
            "parent_email": parent_email,
            "parent_is_container": (
                parent_email is not None
                and is_signed_container_version(parent_email.parent_version)
            ),
            "attachments": (
                attachments_of(version, viewer=viewer_for(request)) if version is not None else []
            ),
            # Files the message or container carried that were not added, and why.
            "left_out": left_out_parts(version) if version is not None else [],
            # The virus check holds this file back until an administrator decides (ADR 0270).
            "locked_note": (
                LOCKED_FILE if version is not None and file_scan.is_locked(version) else ""
            ),
            # A signed container's files read as its contents, not as a message's
            # attachments; the same rows, other words (KO 9.12.2026).
            "is_signed_container": (version is not None and is_signed_container_version(version)),
            # When the source says the file was added to OneNote — a fact of
            # its own, apart from the day of whatever event it supports
            # (docs/adr/0092 §6). ``None`` for a file no import brought.
            "onenote_addition": onenote_addition_of(version) if version is not None else None,
            "nav_active": "teemad",
        },
    )


@dataclass(frozen=True)
class OneNoteAddition:
    """An imported file's OneNote addition time, or the honest absence of one."""

    #: `30.8.2021 11:48` in Tallinn time, or empty when the source has none.
    display: str
    #: The source field it was read from, or empty.
    basis: str
    #: Whether that time is older than the page the file is on now — content
    #: moved or copied in (`app.matters.timeline.ONENOTE_PREDATES_PAGE`).
    predates_page: bool = False


def onenote_addition_of(version: Any) -> OneNoteAddition | None:
    """When the source says this version's file was added to OneNote.

    Read off the import's own row (`LegacySourceResourceImport`) and the source
    resource it copied; ``None`` when no import brought this version — a
    person's upload has no OneNote time to state.
    """
    from django.utils import timezone

    from app.legacy_import.source_pages import LegacySourceResourceImport

    row = (
        LegacySourceResourceImport.objects.filter(document_version=version)
        .select_related("resource", "resource__source_page")
        .first()
    )
    if row is None:
        return None
    added = row.resource.source_added_at
    if added is None:
        return OneNoteAddition(display="", basis="")
    local = timezone.localtime(added)
    page_created = row.resource.source_page.source_created_at
    return OneNoteAddition(
        display=f"{local.day}.{local.month}.{local.year} {local:%H:%M}",
        basis=row.resource.source_added_basis,
        predates_page=bool(page_created and added < page_created),
    )

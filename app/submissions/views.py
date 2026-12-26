"""Submission actions.

All of these are full-page posts that return to the Matter's Dokumendid page,
which is where a Matter's opinions live since the separate per-Matter Arvamused
surface was retired (docs/adr/0061). Sending an opinion is a deliberate act with
legal weight; it does not belong behind an inline control that could be
triggered by a mis-click, and withdrawing one is a POST behind a secondary
disclosure rather than a button under every row somebody is reading.

Every one of them lands on the opinion-filtered file list, and the two that know
which file they changed land on that row. A redirect that went to the retired
address would only be redirected again, which is a hop the reader pays for and
nobody needs.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.documents.models import Document, DocumentVersion
from app.documents.uploads import read_upload
from app.matters.view_support import get_visible_matter
from app.submissions.enums import SentAtPrecision, SubmissionStatus
from app.submissions.forms import (
    REGISTER_PREFIX,
    FinalEvidenceForm,
    MarkSentForm,
    RegisterSentOpinionForm,
    SubmissionMetadataForm,
)
from app.submissions.links import linked_website_overviews
from app.submissions.models import Submission
from app.submissions.opinions import opinions_url, unregistered_opinion_documents
from app.submissions.services import (
    attach_final_evidence_on_open_matter,
    mark_submission_sent_on_open_matter,
    register_sent_opinion_on_open_matter,
    select_final_evidence_on_open_matter,
    set_submission_tags,
    set_submission_website_overviews,
    void_mistaken_registration,
    withdraw_submission,
)


def _visible_submission(request: HttpRequest, pk: Any) -> Submission:
    return get_object_or_404(
        Submission.objects.visible_to(request.user).select_related("matter"), pk=pk
    )


def _back(submission: Submission) -> HttpResponse:
    """Dokumendid, on whichever row this submission is actually on.

    Two rows, because a submission has two shapes. A **sent** one is its file,
    so it is a row in the table and the anchor is that document — the whole
    point being that somebody who has just pressed send lands on the row they
    changed rather than at the top of a ninety-file list.

    Anything else — a draft, one that was just withdrawn, one whose send was
    refused — is *not* in the opinion-filtered table, and anchoring on its
    evidence would point at a row the filter has removed. A draft has its own id
    in the `Arvamused` block; a withdrawal lands on the list, because whether
    its file is still an opinion depends on a role this view has no business
    asking about (docs/adr/0061).
    """
    version = submission.final_version
    if submission.status == SubmissionStatus.SENT and version is not None:
        return redirect(opinions_url(submission.matter, anchor=f"dokument-{version.document_id}"))
    if submission.status == SubmissionStatus.DRAFT:
        return redirect(opinions_url(submission.matter, anchor=f"arvamus-{submission.pk}"))
    return redirect(opinions_url(submission.matter))


@login_required
@business_write_required
@require_http_methods(["POST"])
def attach_evidence(request: HttpRequest, pk: Any) -> HttpResponse:
    """Capture the exact final text, by upload or by selecting existing evidence."""
    submission = _visible_submission(request, pk)
    form = FinalEvidenceForm(request.POST, request.FILES)

    if not form.is_valid():
        messages.error(request, "Vali fail või olemasolev tõend.")
        return _back(submission)

    try:
        if version_id := form.cleaned_data.get("existing_version"):
            # Through the authorization chokepoint, not `document__matter=`.
            # A Matter this reader can open may still hold a document they may
            # not — a child override only ever restricts further — and the
            # Matter-only filter let a crafted post bind one as a submission's
            # final evidence, after which the card printed its filename, size
            # and SHA-256 to everybody who could see the submission.
            #
            # `check_evidence_is_usable` does not close this: it refuses
            # evidence *less* restricted than the submission, which is the
            # other direction (app/core/authorization.py).
            version = get_object_or_404(
                DocumentVersion.objects.filter(
                    document__in=Document.objects.visible_to(request.user).filter(
                        matter=submission.matter
                    )
                ),
                pk=version_id,
            )
            select_final_evidence_on_open_matter(
                submission=submission, version=version, actor=request.user
            )
        else:
            upload = read_upload(form.cleaned_data["upload"])
            attach_final_evidence_on_open_matter(
                submission=submission,
                content=upload.body,
                original_filename=upload.filename,
                mime_type=upload.mime_type,
                actor=request.user,
            )
        messages.success(request, "Lõplik tõend on lisatud.")
    except DomainError as error:
        messages.error(request, str(error))

    submission.refresh_from_db()
    return _back(submission)


@login_required
@business_write_required
@require_http_methods(["POST"])
def mark_sent(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Märgi saadetuks`: the draft goes out now, to the addressees on the form.

    The `Adressaadid` answer is what the draft is sent to, and it is always
    passed — an empty choice as an empty list, never as «whatever the draft had»
    — so the service's one rule decides every refusal: no addressee, no send,
    and nothing written (ENG-041). The form only reads the identifiers; an
    organisation the catalogue does not hold is refused here with its own
    sentence rather than being reported as «no addressee».
    """
    submission = _visible_submission(request, pk)
    form = MarkSentForm(request.POST)
    form.is_valid()

    if form.has_error("recipients") and not form.has_error("recipients", "required"):
        messages.error(request, "Valitud adressaati ei leitud. Laadi leht uuesti ja vali uuesti.")
        return _back(submission)
    refused = _refused_values(form, "channel", "reference")
    if refused:
        messages.error(request, " ".join(refused))
        return _back(submission)

    try:
        mark_submission_sent_on_open_matter(
            submission=submission,
            actor=request.user,
            channel=form.cleaned_data.get("channel", ""),
            reference=form.cleaned_data.get("reference", ""),
            addressees=list(form.cleaned_data.get("recipients") or []),
        )
        messages.success(request, "Arvamus on märgitud saadetuks.")
    except DomainError as error:
        messages.error(request, str(error))

    submission.refresh_from_db()
    return _back(submission)


@login_required
@business_write_required
@require_http_methods(["POST"])
def register_sent(request: HttpRequest, matter_id: Any) -> HttpResponse:
    """One opinion file on this Matter, recorded as having been sent.

    The act the retired page made a four-step errand: create an empty draft,
    find it again, bind it to a file that is already on the record, send it. It
    is one form and one transaction now, and every rule it touches is still
    decided in the service that owns it (`register_sent_opinion`).

    **One rule is decided a layer above it**, and only for this route: the
    Matter must still be open. `register_sent_opinion` deliberately accepts a
    closed one, because that is how the archive apply files a letter really sent
    in 2019 onto a Matter closed in 2019 — but what arrives here is a person
    creating a canonical send on a file somebody has declared finished, which is
    ordinary business work with a backdated field rather than an import. So this
    view posts to `register_sent_opinion_on_open_matter`, which asks the
    question under the Matter's row lock and then delegates (docs/adr/0076).

    **The document is resolved twice on purpose.** The form's `document` choices
    come from the same selector as this — opinion files on this Matter, visible
    to this reader, with no canonical send yet — but a browser submits whatever
    it likes, so the identifier is looked up again in a set built here rather
    than trusted because it validated against a list the response happened to
    render. A crafted post naming a document on another Matter, one this reader
    may not see, or one that is already accounted for, finds nothing and is
    refused (AUTH-003 §21).

    It never reads `Document.current_version` off a document the caller passed:
    the version is taken from the row this view resolved, which is the exact
    binary the page offered.
    """
    matter = get_visible_matter(request, matter_id)
    candidates = {
        str(document.pk): document
        for document in unregistered_opinion_documents(matter, viewer=request.user)
    }
    form = RegisterSentOpinionForm(
        request.POST, prefix=REGISTER_PREFIX, documents=candidates.values()
    )

    if not form.is_valid():
        # Named rather than counted. `Saadetud` and `Adressaat` are now required
        # — a registered send with neither used to succeed and stamp today's
        # date onto a letter nobody had dated (R2-01) — and «Kontrolli välju»
        # above a panel of nine fields does not say which two (§19).
        messages.error(
            request,
            "Saatmise registreerimine ebaõnnestus: " + _refusal_detail(form),
        )
        return redirect(opinions_url(matter))

    document = candidates[form.cleaned_data["document"]]
    # Present by construction — `candidates` only holds documents carrying a
    # `current_version_id` — and refused rather than assumed, because the thing
    # on the other side of this line asserts that Koda sent a specific file.
    version = document.current_version
    if version is None:
        messages.error(request, "Sellel arvamusel ei ole faili, mida saadetuks märkida.")
        return redirect(opinions_url(matter))

    sent_on = form.cleaned_data.get("sent_on")
    try:
        register_sent_opinion_on_open_matter(
            document=document,
            version=version,
            title=form.cleaned_data["title"],
            kind=form.cleaned_data["kind"],
            actor=request.user,
            recipients=list(form.cleaned_data["recipients"]),
            for_information=list(form.cleaned_data["for_information"]),
            joint_submitters=list(form.cleaned_data["joint_submitters"]),
            channel=form.cleaned_data["channel"],
            reference=form.cleaned_data["reference"],
            # A day the sender typed is a day, and midnight in the department's
            # timezone is the honest reading of it. Empty means now, which is a
            # real moment and is stored as one (app/submissions/enums.py).
            # Always a supplied day, never `timezone.now()`: the form requires
            # `Saadetud` and the service refuses a call without it, so this
            # route has no path to a fabricated send date (R2-01).
            sent_at=as_midnight(sent_on),
            sent_at_precision=SentAtPrecision.DATE,
        )
        messages.success(request, "Arvamus on märgitud saadetuks.")
    except DomainError as error:
        messages.error(request, str(error))
        return redirect(opinions_url(matter))

    return redirect(opinions_url(matter, anchor=f"dokument-{document.pk}"))


def _refusal_detail(form: RegisterSentOpinionForm) -> str:
    """Which fields refused, in the words the panel labels them with.

    A full-page POST that lands back on Dokumendid cannot redisplay the bound
    form — the page is rendered by another view, from an unbound one — so the
    message is the only thing carrying the refusal. Listing the labels is what
    that architecture allows; it is the difference between a reader who fixes
    the form and one who tries the same thing again (§19).
    """
    refused = _refused_values(form, "sent_on")
    labels = [
        str(form.fields[name].label or name)
        for name in form.fields
        if name in form.errors and not (name == "sent_on" and refused)
    ]
    if not labels and not refused:
        # A non-field error, or a `document` the browser invented. Nothing to
        # point at, so say so rather than printing an empty list.
        return "kontrolli välju."
    missing = ["täida " + ", ".join(labels) + "."] if labels else []
    return " ".join([*missing, *refused])


def _refused_values(form: forms.Form, *names: str) -> list[str]:
    """«Saadetud: …» for each of these fields that was filled in but not accepted.

    An empty box is not one of them: that is a field to fill in, not a value to correct.
    """
    return [
        f"{form.fields[name].label}: {form.errors[name][0]}"
        for name in names
        if name in form.errors and not form.has_error(name, "required")
    ]


def as_midnight(value: Any) -> Any:
    """A chosen day, as the aware midnight a submission stores.

    The reading the superseded closing composer gave its `Saatmise kuupäev`,
    and for the same reason: `timezone.now()` would stamp
    today onto a letter that went out last month.

    Public, because the chronology's own `Muuda` on a recorded send has to read
    a day exactly as this route does — two readings of «what day is this» would
    be two answers to when Koda wrote to a ministry (`update_sent_opinion_view`,
    QA-023).
    """
    if value is None:
        return None
    return timezone.make_aware(datetime.combine(value, time.min))


@login_required
@business_write_required
@require_http_methods(["POST"])
def withdraw(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Võta tagasi`: one withdrawal, `withdraw_submission`, its state check and its
    `SUBMISSION_WITHDRAWN` row (docs/adr/0120 §6).

    No page offers it since the owner's review of 2026-12-16 («Kustuta» replaced
    it on both places); the route stays on purpose for the records already
    withdrawn and for MCP (docs/adr/0120, amendment of 2026-12-16). `tagasi=teema`
    is a fixed word, never a URL — the rule `documents.views._after_upload`
    states — and returns to the opinion's row on the Teema page.
    """
    submission = _visible_submission(request, pk)
    try:
        withdraw_submission(
            submission=submission, actor=request.user, reason=request.POST.get("reason", "")
        )
        messages.success(request, "Arvamus on tagasi võetud.")
    except DomainError as error:
        messages.error(request, str(error))
    if request.POST.get("tagasi") == "teema":
        return redirect(
            reverse("matters:matter_detail", kwargs={"pk": submission.matter_id})
            + f"#koja-arvamus-{submission.pk}-sisu"
        )
    return _back(submission)


@login_required
@business_write_required
@require_http_methods(["POST"])
def void_registration(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Kustuta» — the opinion row's × and the Dokumendid ⋯ menu (2026-12-16).

    The audited correction of a send recorded by mistake (owner decision J-05,
    r104): `void_mistaken_registration` and nothing else — the status, the
    reason if one was posted (none is asked since 2026-12-16) and its
    `SUBMISSION_REGISTRATION_VOIDED` row. The opinion leaves every count and
    list, with the files added in the same save (owner, 22.12.2026); the
    correction stays in the change log.
    """
    submission = _visible_submission(request, pk)
    try:
        void_mistaken_registration(
            submission=submission,
            actor=request.user,
            reason=request.POST.get("reason", ""),
            with_files=True,
        )
        messages.success(request, "Arvamus on kustutatud.")
    except DomainError as error:
        messages.error(request, str(error))
    if request.POST.get("tagasi") == "teema":
        return redirect(reverse("matters:matter_detail", kwargs={"pk": submission.matter_id}))
    return _back(submission)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def metadata(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Arvamuse märksõnad ja seosed` — the two facts docs/adr/0093 decided.

    **A page rather than a panel, and a small one.** `Submission` had no edit
    surface at all: every route in this module is a POST that performs one act on
    a letter and lands back on `Dokumendid`. Reopening the send to ask for
    metadata would put two optional classification controls in front of the four
    required answers `+ Koja arvamus` exists to keep short, and a second editor
    beside the one ADR 0061 retired is exactly what that record refused. So this
    is one screen that can change two things and cannot change anything else.

    **`GET` is behind the same door as `POST`, deliberately.** This is an edit
    form; a reader who may not author business content is answered 404 by
    `business_write_required` rather than shown a page whose every control would
    refuse them. What a reader sees instead is the read-only list on the opinion's
    own row, which is on a page they may already read.

    **No open-Matter lock**, and that is the existing contract rather than an
    exception invented here. `MatterEditForm` writes a Matter's own `Sildid`
    through `set_tags` on a closed file, and `withdraw` corrects a recorded send
    on one: classifying a record that already exists is a correction of metadata,
    not new canonical business content, and `can_add_content` is the gate for the
    second (docs/adr/0093 §3, docs/adr/0075 §12).

    Both writes happen in one transaction. A cross-Matter overview refuses the
    whole save, so a person who mis-selected one does not find their keywords
    written and their links not.
    """
    submission = _visible_submission(request, pk)
    if submission.status == SubmissionStatus.REGISTERED_IN_ERROR:
        # «Kustuta» took it off every page that links here.
        raise Http404
    if request.method == "GET":
        form = SubmissionMetadataForm(
            submission=submission,
            viewer=request.user,
            initial={
                # Read off this Submission's own assignments and off nothing else.
                # The Matter's tags are deliberately not consulted: a box ticked
                # because the file carries the word would be the inheritance
                # docs/adr/0093 §1 refuses, arriving through a default.
                "tags": list(submission.tags.all()),
                "website_overviews": linked_website_overviews(submission, viewer=request.user),
            },
        )
        return render(request, "submissions/metadata.html", _metadata_context(submission, form))

    form = SubmissionMetadataForm(request.POST, submission=submission, viewer=request.user)
    if not form.is_valid():
        return render(
            request,
            "submissions/metadata.html",
            _metadata_context(submission, form),
            status=400,
        )

    try:
        with transaction.atomic():
            set_submission_tags(
                submission=submission,
                tags=list(form.cleaned_data["tags"]),
                actor=request.user,
            )
            set_submission_website_overviews(
                submission=submission,
                overviews=list(form.cleaned_data["website_overviews"]),
                actor=request.user,
            )
    except DomainError as error:
        form.add_error(None, str(error))
        return render(
            request,
            "submissions/metadata.html",
            _metadata_context(submission, form),
            status=400,
        )

    messages.success(request, "Arvamuse märksõnad ja seosed on salvestatud.")
    return _back(submission)


def _metadata_context(submission: Submission, form: SubmissionMetadataForm) -> dict[str, Any]:
    """What the metadata page renders, resolved once.

    `back_url` is the opinion-filtered file list this page was opened from, so
    `Loobu` lands where `Salvesta` does. It is `opinions_url` rather than
    `_back`'s per-row anchor because a cancelled edit has changed nothing and has
    no row to point at.
    """
    return {
        "submission": submission,
        "matter": submission.matter,
        "form": form,
        "nav_active": "teemad",
        "back_url": opinions_url(submission.matter),
    }

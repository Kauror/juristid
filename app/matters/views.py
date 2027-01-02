"""The Matter page itself: its tabs, its documents and the AI findings. The acts
on it, and every other page, have their own files beside this one.

Views resolve authorization, parse input through a form, call one service
function and render. They contain no workflow rules.

Two conventions worth knowing:

* Every Matter lookup goes through :func:`get_visible_matter`, which raises 404
  rather than 403 for a Matter the user may not see. A 403 would confirm the
  record exists, which is itself a disclosure on a restricted file.
* HTMX fragments re-render the whole surface they belong to rather than patching
  pieces. One render from one query set cannot disagree with itself, which is
  what keeps `Järgmiseks` and the timeline consistent after a composer save.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Sequence
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import F
from django.db.models.functions import ExtractYear
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    QueryDict,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_POST,
    require_safe,
)

from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import Helper
from app.core.authorization import (
    may_write_business_content,
)
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.request_params import bounded_int
from app.core.text import folded_contains
from app.documents import panel as document_panel
from app.documents.enums import DocumentRole
from app.documents.filenames import NFC
from app.documents.models import Document
from app.documents.pending import human_size
from app.documents.services import (
    offered_document_roles,
)
from app.matters import (
    step_launch,
)
from app.matters.document_context import related_records
from app.matters.matter_edit_forms import WorkingDocumentForm
from app.matters.matter_page_support import (
    _header_context,
    _overview_context,
    _reopen_context,
)
from app.matters.return_link import results_return_url
from app.matters.view_support import (
    get_visible_matter,
)
from app.other_work.selectors import redirect_to_other_work
from app.submissions.forms import (
    REGISTER_PREFIX,
    MarkSentForm,
    RegisterSentOpinionForm,
)
from app.submissions.opinions import (
    OPINION_ROLE_FILTER,
    open_drafts,
    opinion_document_ids,
    opinions_url,
    sent_submission_by_document,
    unregistered_opinion_documents,
)

# ---------------------------------------------------------------------------
# The Matter page
# ---------------------------------------------------------------------------


@require_safe
@login_required
def matter_detail(request: HttpRequest, pk: Any) -> HttpResponse:
    try:
        matter = get_visible_matter(request, pk)
    except Http404:
        # Search, ChatGPT and related materials address every record here (docs/adr/0290).
        return redirect_to_other_work(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    # The `Saatja` checkboxes iterate the institution catalogue the bar's forms
    # have already read (`workspace_forms`, the same `order_by("name")`), so the
    # header's own lazy read of it is never evaluated on this page (HR-12).
    context["organisations"] = context["organisation_catalogue"]
    # `?ava=…` — a structured step's control without scripting: the page with
    # its canonical form open (docs/adr/0168 §2). Reads only; writes nothing.
    step_launch.apply_open_request(request, matter, context)
    context["tab"] = "teema"
    context["nav_active"] = "teemad"
    # «Tagasi tulemustesse», only when this page was opened from a narrowed
    # Teemad list (`app.matters.return_link`).
    context["results_return_url"] = results_return_url(request, pk=matter.pk)
    return render(request, "matters/matter_detail.html", context)


@require_safe
@login_required
def matter_registers(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Registritest»: the register watch on this one Teema (owner, 2026-11-21).

    The Teema tab's column context as well, because the rail stands beside this
    column exactly as it does there: switching tabs must not move it. The
    findings and the watch come from `app.register_watch.views.teema_panel`,
    which reads only what `pending_for` lets this reader see.
    """
    from app.register_watch.views import teema_panel

    matter = get_visible_matter(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context.update(teema_panel(request.user, matter))
    context["tab"] = "registrid"
    context["nav_active"] = "teemad"
    return render(request, "matters/matter_registers.html", context)


@require_POST
@login_required
def register_note_seen(request: HttpRequest, pk: Any) -> HttpResponse:
    """The Teema's page showed this person a failing register, or they pressed ×."""
    from app.register_watch import coverage

    matter = get_visible_matter(request, pk)
    coverage.mark_seen(
        request.user,
        matter,
        str(request.POST.get("allikas", "")),
        str(request.POST.get("alates", "")),
    )
    if request.headers.get("HX-Request"):
        return HttpResponse("")
    return HttpResponseRedirect(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))


@login_required
@require_GET
def matter_ai(request: HttpRequest, pk: Any) -> HttpResponse:
    """«AI»: what the switched-on AI helpers prepared for this one Teema (ADR 0255).

    Owner, 16.12.2026. The same wrapper, header and rail as `Registritest`. The
    findings come from `app.ai_helpers.teema.panels`, which reads opinions and
    Kaasamised through `visible_to` for this reader; a Teema with nothing to show
    (or every helper off) answers 404, as a tab that is not drawn should.
    """
    matter = get_visible_matter(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    if context["ai_waiting"] is None:
        raise Http404(AI_NOT_HERE)
    context["ai_panels"] = ai_teema.panels(request.user, matter)
    context["ai_may_decide"] = may_write_business_content(request.user)
    context["tab"] = "ai"
    context["nav_active"] = "teemad"
    page = render(request, "matters/matter_ai.html", context)
    ai_teema.opened(context["ai_panels"])
    return page


@login_required
@business_write_required
@require_http_methods(["POST"])
def matter_ai_decide(request: HttpRequest, pk: Any, helper: str, finding: Any) -> HttpResponse:
    """«Kinnita» or «Jäta kõrvale» one finding on the «AI» tab, as the signed-in writer.

    The finding must belong to this Teema, its helper must be switched on, and the
    reader must see the opinion or Kaasamine it rests on; anything else is 404.
    The decision goes through the helper's own service, which writes the Teema
    through the ordinary services (`set_policy_areas`, `change_track`,
    `update_engagement`) and refuses a decided or stale finding.
    """
    from app.ai_helpers import survey_match, switches, valdkond
    from app.ai_helpers.models import SurveyMatch, ValdkondProposal

    matter = get_visible_matter(request, pk)
    chosen = {
        "valdkond": Helper.VALDKOND,
        "kusimustik": Helper.SURVEY_MATCH,
    }.get(helper)
    if chosen is None or not switches.is_on(chosen):
        raise Http404(AI_NOT_HERE)
    decision = request.POST.get("otsus")
    try:
        if chosen == Helper.VALDKOND:
            proposal = ValdkondProposal.objects.filter(pk=finding, matter=matter).first()
            if proposal is None:
                raise Http404(AI_NOT_HERE)
            if decision == "kinnita":
                valdkond.accept(proposal, actor=request.user)
                messages.success(request, "Valdkond ja menetlusliik lisati teemale.")
            elif decision == "jata":
                valdkond.dismiss(proposal, actor=request.user)
                messages.success(request, "Ettepanek jäeti kõrvale.")
            else:
                raise DomainError("Tundmatu otsus.")
        else:
            match = SurveyMatch.objects.filter(
                pk=finding, engagement__in=ai_teema._engagements(request.user, matter)
            ).first()
            if match is None:
                raise Http404(AI_NOT_HERE)
            if decision == "kinnita":
                survey_match.accept(match, actor=request.user)
                messages.success(request, f"Küsimustik {match.survey_id} seoti kaasamisega.")
            elif decision == "jata":
                survey_match.dismiss(match, actor=request.user)
                messages.success(request, f"Küsimustiku {match.survey_id} ettepanek jäeti kõrvale.")
            else:
                raise DomainError("Tundmatu otsus.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(
        reverse("matters:matter_ai", kwargs={"pk": matter.pk}) + f"#ai-{chosen.lower()}"
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def matter_ai_decide_key(request: HttpRequest, pk: Any, helper: str) -> HttpResponse:
    """A decision on a finding of a helper that brings its own section (ADR 0264).

    ``helper`` is the slug the helper registered (`ai_teema.DECIDERS`); the finding
    (``leid``) and the pressed button (``otsus``) are in the body. The helper must be
    switched on and the reader must see the Teema; the helper's own function refuses a
    finding that is not this Teema's (404) or one already decided.
    """
    from app.ai_helpers import switches

    matter = get_visible_matter(request, pk)
    ai_teema.load()
    found = ai_teema.DECIDERS.get(helper)
    if found is None or not switches.is_on(found[0]):
        raise Http404(AI_NOT_HERE)
    chosen, decide = found
    try:
        note = decide(
            request.user,
            matter,
            str(request.POST.get("leid", "")),
            str(request.POST.get("otsus", "")),
            request.POST,
        )
        if note:
            messages.success(request, note)
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(
        reverse("matters:matter_ai", kwargs={"pk": matter.pk}) + f"#ai-{chosen.lower()}"
    )


#: The «AI» tab's 404: a finding not on this Teema, or a helper switched off.
AI_NOT_HERE = "Seda AI leidu siin ei ole."


@require_safe
@login_required
def matter_position(request: HttpRequest, pk: Any) -> HttpResponse:
    """The retired per-Matter `Arvamused` address, kept so bookmarks still work.

    What this page was is now two things that already existed. An opinion is a
    file, so it is a row on **Dokumendid** — badged `Arvamus`, carrying the date
    it went out and who it went to, with the send's own details and
    `Võta tagasi` behind the row's `⋯`. Finding an opinion *across* the
    department is still the Arvamused workspace at `/arvamused/`, which this
    change does not touch (docs/adr/0047, docs/adr/0061).

    What it was in between those two was a third copy of the same letter, under
    a heading that repeated the rail above it, with the file's checksum, its
    byte size and the archive importer's match reasoning printed under every
    row — and `Võta tagasi` as the most prominent control on a reading surface.

    **A redirect and not a 404**, because the contract this route owes is that
    an old link still reaches the Matter's opinion material — not that a page
    keeps existing. It lands on Dokumendid filtered to `Arvamus`, so a reader
    who saved this address to see one Matter's opinions still opens exactly
    that; the drafts block and `Seotud arhiivikirjad` render there regardless of
    the filter, so nothing the old page listed is missing from where it lands.

    **Authorization first.** `get_visible_matter` runs before anything is
    reversed, so an unauthorized caller gets the same 404 they always did rather
    than a redirect that confirms the Matter exists — the whole reason that
    helper answers 404 instead of 403.

    Temporary rather than permanent, deliberately: a 301 is cached by the
    browser until it is cleared, and this address should keep passing through a
    view that checks who is asking.
    """
    matter = get_visible_matter(request, pk)
    return redirect(opinions_url(matter))


def _historical_context(matter: Any, user: Any) -> dict:
    """Historical source material for a Matter, or nothing at all.

    Imported lazily: `app.legacy_import` imports the matters app, and doing this
    at module scope closes the circle. A Matter with no OneNote history gets an
    empty dict and the templates render nothing — a heading over an empty list
    reads as a data-quality problem rather than as an absence (Stage-2D 35).
    """
    from app.legacy_import.historical_views import historical_summary

    return historical_summary(matter, user)


def _lovable_source_links(matter: Any) -> list[dict[str, str]]:
    """The OneNote page a Lovable-imported Teema's register row linked, if any.

    Read from the immutable `MatterSourceReference`, exactly as Lovable held it,
    and only an ``https://`` address: a stored value is a link to follow, never
    markup or a script scheme (docs/adr/0191 §6). The page behind it is not
    fetched; the reader's own Microsoft sign-in decides what they see.

    **The newest observation's link** (docs/adr/0192 §5): when the nightly
    synchronisation sees Lovable point at another page it appends a new
    reference beside the pilot's, which stays as it was, and the Teema links
    where Lovable links now.
    """
    from app.legacy_import.lovable_pilot import SOURCE_SYSTEM
    from app.legacy_import.models import MatterSourceReference

    urls = (
        MatterSourceReference.objects.filter(matter=matter, source_system=SOURCE_SYSTEM)
        .exclude(onenote_url="")
        .order_by("-created_at")
        .values_list("onenote_url", flat=True)
    )
    return [{"url": url} for url in urls[:1] if url.startswith("https://")]


#: The `aasta` value of the OneNote files whose addition date is unknown.
UNKNOWN_YEAR = "teadmata"


def with_list_dates(documents: Any) -> Any:
    """Annotate and order Dokumendid rows by the date each row prints (docs/adr/0206).

    * ``onenote_imported`` — the OneNote capture or archive import brought this
      file (an `IMPORTED` `LegacySourceResourceImport` row names it);
    * ``onenote_added_at`` — when the source says it was added to OneNote
      (`LegacySourceResource.source_added_at`, the block's creation time), or
      ``None`` when the source has none: never the import, the copy or the
      block's modification time;
    * ``list_at`` — the row's date: ``onenote_added_at`` for an imported file,
      ``created_at`` (the upload) for every other one, ``None`` for an imported
      file with no known addition time.

    * ``onenote_date_conflict`` — the import rows naming this file disagree on
      its addition time. It then reads as unknown and says why; no MIN or MAX
      is chosen for it.

    Ordered newest first by ``list_at``, the undated OneNote files after every
    dated row (where they claim nothing), ties by upload, then by id, so a page
    boundary never moves between two loads. A person's upload keeps its own date
    and its order among the other uploads.
    """
    from django.db.models import (
        Case,
        Count,
        DateTimeField,
        Exists,
        IntegerField,
        OuterRef,
        Subquery,
        Value,
        When,
    )
    from django.db.models.functions import Coalesce

    from app.legacy_import.source_pages import LegacySourceResourceImport, ResourceImportState

    imports = LegacySourceResourceImport.objects.filter(
        document=OuterRef("pk"), state=ResourceImportState.IMPORTED
    )
    distinct_dates = (
        imports.order_by()
        .values("document")
        .annotate(n=Count("resource__source_added_at", distinct=True))
        .values("n")[:1]
    )
    return (
        documents.annotate(
            onenote_imported=Exists(imports),
            onenote_dates=Coalesce(Subquery(distinct_dates, output_field=IntegerField()), Value(0)),
        )
        .annotate(
            onenote_date_conflict=Case(
                When(onenote_dates__gt=1, then=Value(True)),
                default=Value(False),
            ),
            onenote_added_at=Case(
                When(
                    onenote_dates=1,
                    then=Subquery(
                        imports.exclude(resource__source_added_at__isnull=True)
                        .order_by("created_at")
                        .values("resource__source_added_at")[:1]
                    ),
                ),
                default=Value(None),
                output_field=DateTimeField(),
            ),
        )
        .annotate(
            list_at=Case(
                When(onenote_imported=True, then=F("onenote_added_at")),
                default=F("created_at"),
                output_field=DateTimeField(),
            )
        )
        .order_by(F("list_at").desc(nulls_last=True), "-created_at", "-pk")
    )


#: How many evidence rows the Dokumendid table renders before it offers
#: "Näita rohkem". A file with forty documents is real; forty rows above the
#: fold is not what somebody opening the tab is looking for.
DOCUMENT_PAGE_SIZE = 12


#: What each Dokumendid filter is called on the chip that removes it.
DOCUMENT_FILTER_LABELS: dict[str, str] = {
    "otsi": "Otsing",
    "roll": "Roll",
    "aasta": "Aasta",
}


def _document_filter_chips(params: Any, *, roll_labels: dict[str, str]) -> list[dict[str, str]]:
    """The active Dokumendid filters, each with the link that takes it off.

    **A count under a heading has to say what it counted.** Attaching evidence to
    an opinion redirects to this page carrying `?roll=arvamus`, so `Failid` came
    back reading «1 faili» on a Matter holding nine — technically the filtered
    result count, and visually indistinguishable from the total. Nobody had
    asked for a filter; the redirect applied one on their behalf, and the only
    thing on the page admitting it was a `<select>` further up (post-QA R2-13).

    The filter is not removed: landing on the opinion you just filed, with the
    other eight files out of the way, is what the redirect is *for*. What is
    added is the sentence saying so, in the chip language the register already
    uses — name the filter, name its value, and make the chip itself the way
    back (`_active_filters`, templates/matters/partials/register_results.html).

    `roll` is displayed through the menu's own labels, so the chip reads
    «Roll: Arvamus» rather than «Roll: arvamus» or, worse, the stored
    `KODA_SUBMISSION_FINAL` a saved link may still carry.
    """
    chips: list[dict[str, str]] = []
    for name, label in DOCUMENT_FILTER_LABELS.items():
        value = (params.get(name) or "").strip()
        if not value:
            continue
        without = params.copy()
        without.pop(name, None)
        chips.append(
            {
                "name": name,
                "label": label,
                "value": roll_labels.get(value, value) if name == "roll" else value,
                "remove_query": without.urlencode(),
            }
        )
    return chips


def _role_filter_choices() -> list[tuple[str, str]]:
    """The Roll filter's vocabulary, with `Arvamus` where the stored role was.

    `KODA_SUBMISSION_FINAL` is substituted rather than added beside, for two
    reasons. It is an implementation label and a lawyer should never read one;
    and it is the *narrower* of the two questions — it cannot express "…or the
    exact file of a sent opinion", which is the other half of what an opinion is
    (`app/submissions/opinions.py`). Offering both would put two options on the
    menu that look like synonyms and are not.

    Substituted in place rather than moved to the front: the rest of the list
    keeps the order it has always had, and reordering a menu is how somebody's
    muscle memory picks the wrong filter.
    """
    return [
        (OPINION_ROLE_FILTER, "Arvamus")
        if value == DocumentRole.KODA_SUBMISSION_FINAL
        else (value, label)
        for value, label in DocumentRole.choices
    ]


def _upload_role_choices() -> list[tuple[str, str]]:
    """The upload panel's roles, over the *stored* vocabulary.

    The filter may invent a value because it only has to survive a round trip
    through the query string. This select posts a `Document.role`, so every
    value here is a real one.

    Narrower than the filter in two respects. `UPLOAD_ROLES_NOT_OFFERED` is
    dropped here and nowhere else, so a role that is no longer a sensible thing
    to *choose* is still a role a stored document may *have*. And
    `UPLOAD_REFUSED_ROLES` — `Arvamus` — is dropped because the upload service
    refuses it: a file filed here under it was an opinion nobody had said was
    sent, and the Chamber's opinion is recorded on the Teema page with its send
    (docs/adr/0061, amendment of 2026-09-27). The filter still offers `Arvamus`,
    because finding the opinions a Matter holds is exactly what it is for.
    """
    return offered_document_roles()


def _document_display_name(document: Any) -> str:
    """What the row prints as the file's name — the title, or the filename.

    The same choice the template makes, made once here so the duplicate check
    and the rendering cannot disagree about which string is on the page.
    """
    if document.title:
        return str(document.title)
    version = document.current_version
    return str(version.original_filename) if version is not None else ""


def _mark_duplicate_names(documents: Sequence[Any]) -> None:
    """Give rows that print the same name something that tells them apart.

    Two different files both called `dup.txt` rendered as four cells identical
    in every visible column — name, role, date, person — and the stored bytes
    were correct and distinct all along. The defect was display ambiguity, so
    the fix is display (QA-016).

    **Nothing is rejected.** Identical filenames and identical bytes are both
    legitimate evidence acts: a ministry sends the same annex twice, a
    colleague files a copy under a second step. This only makes them
    distinguishable.

    **Human-readable, and nothing internal.** The upload's own clock time, which
    a person recognises from their mail client and their download folder, and
    the file's size — never a storage key, a UUID or a path. An ordinal is the
    last resort and is used only where two rows are otherwise identical down to
    the minute, because «(1)» says nothing about the file and is worth printing
    only when the alternative is silence.

    Set on rows the page already holds, so it costs no query: the duplicate
    check reads the same list that is about to be rendered.
    """
    seen: dict[str, list[Any]] = {}
    for document in documents:
        # Keyed in NFC: the same name spelled with decomposed letters is the
        # same name on the page, and exactly the twin this exists to mark
        # (ENG-088).
        key = unicodedata.normalize("NFC", _document_display_name(document))
        seen.setdefault(key, []).append(document)

    for rows in seen.values():
        if len(rows) < 2:
            continue
        marks: list[str] = []
        for document in rows:
            parts = [timezone.localtime(document.created_at).strftime("%H:%M")]
            version = document.current_version
            if version is not None and version.size_bytes:
                parts.append(human_size(version.size_bytes))
            marks.append(" · ".join(parts))
        for index, (document, mark) in enumerate(zip(rows, marks, strict=True), start=1):
            # An ordinal only where the mark itself repeats — two files of the
            # same size uploaded in the same minute.
            document.duplicate_hint = mark if marks.count(mark) == 1 else f"{mark} · {index}."


def _linked_document(request: HttpRequest) -> uuid.UUID | None:
    """The document a link to Dokumendid names (`?dokument=`), or ``None`` when garbled."""
    try:
        return uuid.UUID((request.GET.get("dokument") or "").strip())
    except ValueError:
        return None


@require_safe
@login_required
def matter_documents(request: HttpRequest, pk: Any) -> HttpResponse:
    """The file workspace: immutable evidence, then living working references.

    The two are queried together and split in Python — one query, one ordering
    — because `has_working_document` is a property of the row rather than a
    column, and the tab has to be able to say how many of each there are before
    it decides what to render.

    Filename search, role and year are ordinary query-string filters, like the
    register's: a filtered view is a link somebody can send.

    **This is also where a Matter's opinions live** since the separate
    per-Matter Arvamused page was retired. An opinion is a file, so it is a row
    in this table with an `Arvamus` badge, the date it went out and who it went
    to; the send's own details and every write action sit behind that row's `...`
    and in the collapsed `Arvamused` block under the table. What the page does
    *not* do is print the evidence mechanics again — the checksum, the importer's
    match reasoning, the version and the size a second time — which is what made
    the retired surface a third copy of the same letter (docs/adr/0061).

    The table is four columns: `Fail`, `Roll`, `Kuupäev`, `Lisas`. `Versioon`
    and `Maht` went the same way as the mechanics above, and the per-version
    prefetch went with them: nothing on this page reads a document's history any
    more, so asking for every version of every row was a query bought for a cell
    that is not rendered. The history is in the document's panel, which loads
    it for the one document a reader is looking at.
    """
    try:
        matter = get_visible_matter(request, pk)
    except Http404:
        return redirect_to_other_work(request, pk)  # docs/adr/0290
    documents = (
        Document.objects.filter(matter=matter)
        .visible_to(request.user)
        # `matter` too (ENG-079): every row's Piiratud badge asks
        # `is_restricted`, which reads the parent Matter's visibility, and without
        # the join that was one query per document — 70 on a dense `?koik=1`.
        .select_related("current_version", "created_by", "matter")
    )
    # Each row's own date and what kind of date it is, ordered by it
    # (docs/adr/0206): a file the OneNote import brought reads on the day it
    # was added to OneNote, every other file on its upload day as before.
    documents = with_list_dates(documents)

    # The years offered are the Teema's, whatever the list is narrowed to.
    every_document = documents

    term = (request.GET.get("otsi") or "").strip()
    role = (request.GET.get("roll") or "").strip()
    year = (request.GET.get("aasta") or "").strip()

    # Which documents are the Chamber's opinion, asked once for the whole page.
    # The badge, the filter and the per-row send all read this one answer, so no
    # arrangement of them can disagree about what an opinion is.
    opinion_ids = opinion_document_ids(matter, viewer=request.user)
    sends = sent_submission_by_document(matter, viewer=request.user)

    # A saved `?roll=KODA_SUBMISSION_FINAL` link keeps working and is read as
    # the union rather than as the bare role. It returns a strict superset of
    # what it used to — everything the role matched, plus the sent opinions
    # whose file was never reclassified — which is what somebody who saved that
    # link was looking for, and it leaves the menu below agreeing with the URL
    # instead of showing «Roll — kõik» over an active filter.
    if role == DocumentRole.KODA_SUBMISSION_FINAL:
        role = OPINION_ROLE_FILTER

    if term:
        # Both sides in NFC (ENG-088). The term as typed, and the stored names
        # at read time: a file named on a Mac holds `õ` as two code points, and
        # that row cannot be rewritten.
        #
        # Then folded, as every other list a reader narrows by typing is
        # (`folded_contains`, QA26-ARCH-09): «markused» finds «Märkused» here
        # as it does in the header search, Arvamused and Ajaloolised kirjad
        # (FUNB-08).
        needle = unicodedata.normalize("NFC", term)
        documents = documents.annotate(
            title_nfc=NFC("title"),
            filename_nfc=NFC("current_version__original_filename"),
        ).filter(folded_contains(needle, "title_nfc", "filename_nfc"))
    if role == OPINION_ROLE_FILTER:
        documents = documents.filter(pk__in=opinion_ids)
    elif role in DocumentRole.values:
        documents = documents.filter(role=role)
    # A year PostgreSQL can compare with, or no year filter. `isdigit()` alone
    # let `999999999999` through to a `bigint out of range` (ENG-046); the
    # chip below names the year only when it was applied.
    applied_year = bounded_int(year, default=0, minimum=1, maximum=9999)
    if year == UNKNOWN_YEAR:
        # The OneNote files whose source has no addition time (owner decision
        # D8): a year of their own to find them by, never a year guessed.
        documents = documents.filter(onenote_imported=True, onenote_added_at__isnull=True)
    else:
        year = str(applied_year) if applied_year else ""
        if applied_year:
            documents = documents.filter(list_at__year=applied_year)

    # The filters as they were actually applied, which is what the chips name
    # and what their removal links rebuild. `koik` is deliberately not carried:
    # taking a filter off starts the list again from the top, the same way the
    # register drops `leht` (`_active_filters`).
    applied_filters = QueryDict(mutable=True)
    for name, value in (("otsi", term), ("roll", role), ("aasta", year)):
        if value:
            applied_filters[name] = value

    # Counted and sliced in the database (ENG-125). The table shows twelve rows
    # of evidence, and a Matter holding hundreds used to load every one of them
    # — and every working reference — to throw all but twelve away.
    # `has_working_document` is `sharepoint_item_id` being set, so the split is
    # a column filter rather than a property read per row.
    evidence = documents.filter(sharepoint_item_id="")
    working = list(documents.exclude(sharepoint_item_id=""))
    show_all = request.GET.get("koik") == "1"
    evidence_total = evidence.count()
    visible_evidence = list(evidence if show_all else evidence[:DOCUMENT_PAGE_SIZE])
    # `?dokument=` — a link to one file's row (`app.search.links.document_path`).
    # A file past the first page has no row to arrive at, so the whole list is
    # drawn. Looked for in `evidence`, which is already the reader's own scope:
    # an identifier they may not see changes nothing on the page.
    linked = _linked_document(request)
    if (
        linked is not None
        and not show_all
        and linked not in {row.pk for row in visible_evidence}
        and evidence.filter(pk=linked).exists()
    ):
        visible_evidence = list(evidence)

    # `&paneel=` draws that file's panel already open beside the list: where the
    # ways into it lead without script, and where a refused correction returns
    # with its reason (`app/documents/panel.py`). Read in the same scope.
    part = request.GET.get(document_panel.PANEL_PARAM, "")
    opened = (
        every_document.filter(pk=linked).first()
        if linked is not None and part in document_panel.PARTS
        else None
    )

    # `Seotud kirje` — the record each file on this page was captured with, from
    # the explicit links and nothing else, read once for the page and through
    # both ends' visibility (JUR-CASE-12, docs/adr/0129 §10).
    contexts = related_records(visible_evidence, viewer=request.user)
    for document in visible_evidence:
        # Resolved per row here rather than in the template, so the page cannot
        # start asking the database a question of its own inside a loop.
        document.is_opinion = document.pk in opinion_ids
        document.opinion_send = sends.get(document.pk)
        document.related_records = contexts.get(document.pk, [])
        document.role_label = (
            "Arvamus"
            if document.role == DocumentRole.KODA_SUBMISSION_FINAL
            else document.get_role_display()
        )
    _mark_duplicate_names(visible_evidence)

    # Opinion files this Matter holds that no Submission has ever accounted for.
    # They are the candidates for «Registreeri saatmine», and the only reason
    # that control is still on this page at all: a file uploaded as `Arvamus`
    # before that choice left `Lae dokument` records that Koda has it, never that
    # Koda sent it, and only a person can close that gap (§18). Nothing creates
    # a new one — the upload refuses the role — so on almost every Matter this
    # list is empty and the block it feeds is not rendered (docs/adr/0061,
    # amendment of 2026-09-27).
    #
    # The rule lives in `unregistered_opinion_documents` rather than here,
    # because it also lived in `app/submissions/views.py` — and a candidate rule
    # written as two list comprehensions is one that gets fixed in one of them.
    # A draft's own final evidence is excluded by it: that file's correct
    # operation is `Märgi saadetuks` on the draft below, and offering it here as
    # well produced a second, parallel SENT Submission for the same bytes, on a
    # Matter that then read `1 koostamisel` beside a sent opinion of the same
    # text (R2-01).
    unregistered = unregistered_opinion_documents(matter, viewer=request.user)
    drafts: list[Any] = open_drafts(matter, viewer=request.user)
    # `Märgi saadetuks` asks who the letter goes to, on each draft that has its
    # file, opening on the addressees the draft already names (ENG-041).
    for draft in drafts:
        if draft.final_version_id:
            draft.send_form = MarkSentForm(draft=draft)

    # Historical letters already filed onto this Matter. Imported lazily for the
    # same reason `_historical_context` is: `app.legacy_import` imports the
    # matters app, and a module-level import here would close the circle.
    from app.legacy_import.opinion_links import archive_letters_for_matter

    # The rail stands beside the files as on the other two tabs (owner,
    # 2026-11-22), so the Teema column's context is read here too.
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context.update(
        {
            "source_links": _lovable_source_links(matter),
            "tab": "dokumendid",
            "nav_active": "teemad",
            "evidence_documents": visible_evidence,
            "evidence_total": evidence_total,
            "evidence_hidden": max(evidence_total - len(visible_evidence), 0),
            "working_documents": working,
            "panel_html": (
                document_panel.render_panel(request, opened, part=part) if opened else ""
            ),
            "panel_close_url": document_panel.list_path(opened) if opened else "",
            "working_linked": linked is not None and linked in {row.pk for row in working},
            "document_roles": _role_filter_choices(),
            "upload_roles": _upload_role_choices(),
            # Only the years this Matter actually has files from. A dropdown
            # offering ten empty years is a dropdown that teaches people the
            # filter does not work.
            # Asked of the database, in the active zone (Europe/Tallinn) — the
            # same year `created_at__year` filters on above and the row's date
            # prints. In UTC a file uploaded 1.01 at 00:30 was offered as the
            # year before and then filtered out of it (bounty A-03).
            #
            # The year of each row's own date (docs/adr/0206), so a 2021
            # OneNote file is offered under 2021 and not under its import year.
            "document_years": list(
                every_document.exclude(list_at__isnull=True)
                .annotate(list_year=ExtractYear("list_at"))
                .order_by("-list_year")
                .values_list("list_year", flat=True)
                .distinct()
            ),
            "document_year_unknown": every_document.filter(
                onenote_imported=True, onenote_added_at__isnull=True
            ).exists(),
            "document_filters": {"otsi": term, "roll": role, "aasta": year},
            "document_filters_active": bool(term or role or year),
            # Built from the *applied* values rather than from `request.GET`, so
            # the chip says what actually narrowed the table: a saved
            # `?roll=KODA_SUBMISSION_FINAL` link was read as the opinion union
            # above, and a chip echoing the raw parameter would name a filter
            # the page is not running (post-QA R2-13).
            "document_filter_chips": _document_filter_chips(
                applied_filters, roll_labels=dict(_role_filter_choices())
            ),
            "working_document_form": WorkingDocumentForm(),
            # Each add form's one-time token (`salvestus`): a replayed or
            # double-sent save of the same drawn form adds no second Document
            # (`documents.services.spend_document_form`).
            "document_save_once_tokens": {"dokument": uuid.uuid4(), "toodokument": uuid.uuid4()},
            "can_write": may_write_business_content(request.user),
            # Two different questions, and this page has to ask both.
            #
            # `can_write` is about the **reader**: may this person record
            # business content anywhere. `can_add_content` is about the
            # **Matter** as well: a closed teema accepts no new canonical
            # content from normal interactive work — no upload, no new opinion,
            # no registered send, and no advancing of a draft that is sitting
            # there. Reopening it is how work continues, and the banner above
            # the table offers exactly that (docs/adr/0075 §12).
            #
            # It hides controls; it decides nothing. Every route behind them
            # takes the Matter's row lock and refuses a closed one on its own,
            # because the browser that posts may be holding a page from before
            # the closure (`app/submissions/services.py`,
            # `app/documents/services.py`).
            #
            # Reading is untouched: the files, the sent opinions, their
            # details, `Ava`, `↓` and the archive letters are all still here.
            "can_add_content": may_write_business_content(request.user) and matter.is_open,
            "historical": _historical_context(matter, request.user),
            # Unfinished opinion records from before the Dokumendid creation
            # surface was retired, and nothing else. The block that reads these
            # renders only when one of them exists, offers no way to start a new
            # opinion, and never lists the sent opinions already in the table
            # above it. A new opinion is `Lisa teemale → Koja arvamus`.
            "opinion_drafts": drafts,
            "unregistered_opinions": unregistered,
            "register_form": RegisterSentOpinionForm(
                prefix=REGISTER_PREFIX, documents=unregistered
            ),
            # Two different kinds of record, and the weaker one is kept visually
            # apart from the file table. A canonical Submission says Koda sent an
            # opinion; an archive letter says we hold a file somebody judged to
            # concern this Matter, with no date or recipient promoted to a
            # canonical fact. `archive_letters_for_matter` asks `may_read_archive`
            # itself and answers with an empty list where it must, so a reader
            # without the corpus gets no rows, no count and no hint there are any
            # (docs/adr/0028, docs/adr/0056).
            "archive_letters": archive_letters_for_matter(matter, reader=request.user),
            **_reopen_context(matter),
        }
    )
    return render(request, "matters/matter_documents.html", context)

"""«Seotud materjalid» over HTTP: one read fragment, one picker, six decisions.

The section on the Matter page is rendered by `app.matters.matter_page_support` from the
selectors, with suggestions closed. Everything that costs more than two queries
happens here, when somebody asks:

* ``section`` — GET. The whole section, with suggestions computed when
  ``?avatud=1`` is present. An HTMX request gets the fragment and swaps it over
  the section it came from; a plain request gets a small page of its own, so
  the feature works with scripting off. **Read only.** Nothing is written by
  opening, expanding, paging or showing the hidden candidates.
* ``picker`` — GET, writers only. Five Matters for «Lisa seotud teema», through
  the same authorized ranking the header search uses.
* The six POST routes — ``login_required``, ``business_write_required``, POST
  only, CSRF. Each resolves its target through the population the caller may
  see, hands the resolved objects to `services`, and answers with the section
  re-rendered (HTMX) or a redirect back to the section (plain form). A target
  the caller may not see is a 404, exactly like a Matter they may not open:
  no route here confirms that a restricted record exists (docs/adr/0037).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.core.authorization import may_write_business_content
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.middleware import is_htmx
from app.legacy_import.opinion_access import may_read_archive
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.matters.models import Matter
from app.related_materials import engine, selectors, services
from app.search.services import clean_query, search_matters
from app.submissions.models import Submission

SECTION_TEMPLATE = "related_materials/partials/section.html"
PAGE_TEMPLATE = "related_materials/section_page.html"
DRAFT_TEMPLATE = "related_materials/partials/draft_suggestions.html"
PICKER_TEMPLATE = "related_materials/partials/picker_results.html"
DRAFT_PICKER_TEMPLATE = "related_materials/partials/draft_picker_results.html"

#: How many Matters «Lisa seotud teema» offers for one query. The header
#: dropdown shows five; one more is fetched so «is there more» costs no count.
PICKER_LIMIT = 5
MIN_PICKER_CHARACTERS = 2

#: The POST vocabulary for a candidate's kind.
KIND_MATTER = "teema"
KIND_SUBMISSION = "arvamus"
KIND_ARCHIVE = "arhiiv"

SECTION_ANCHOR = "#seotud-materjalid"


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def _visible_matter(request: HttpRequest, pk: Any) -> Matter:
    """The Matter the section is about, or 404 — never 403."""
    queryset = (
        Matter.objects.visible_to(request.user)
        .select_related("addressee_organisation", "stage", "superseded_by")
        .prefetch_related("tags", "policy_areas", "source_organisations")
    )
    return get_object_or_404(queryset, pk=pk)


def _uuid(value: Any) -> uuid.UUID:
    try:
        return uuid.UUID(str(value or ""))
    except ValueError as error:
        raise Http404("Sellist kirjet ei ole.") from error


def _target_matter(viewer: Any, value: Any) -> Matter:
    return get_object_or_404(Matter.objects.visible_to(viewer), pk=_uuid(value))


def _target_submission(viewer: Any, value: Any) -> Submission:
    return get_object_or_404(
        Submission.objects.visible_to(viewer).not_deleted().select_related("matter"),
        pk=_uuid(value),
    )


def _target_binary(viewer: Any, value: Any) -> OpinionArchiveBinary:
    if not may_read_archive(viewer):
        raise Http404("Sellist kirjet ei ole.")
    return get_object_or_404(OpinionArchiveBinary, pk=_uuid(value))


def _flag(source: Any, name: str) -> bool:
    return source.get(name) == "1"


def _limit(source: Any) -> int:
    try:
        return int(source.get("piir") or engine.DEFAULT_LIMIT)
    except (TypeError, ValueError):
        return engine.DEFAULT_LIMIT


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PickerHit:
    """One «Lisa seotud teema» result.

    `stage_label` is «Juba varasem etapp» or «Juba hilisem etapp» for a stage of
    this Teema's own continuation history: the row is shown so the person who
    searched for it finds it, and offers no «Seo teemaga» (QA-14).
    """

    matter: Matter
    stage_label: str = ""


def _picker_results(request: HttpRequest, matter: Matter, query: str) -> list[PickerHit]:
    """Matters for «Lisa seotud teema»: the header search's own ranking, minus
    this Matter and the ones already related to it.

    A stage of the continuation history stays in the list, labelled and without
    an add control, even when it is also related by hand: somebody looking for
    it should learn it is already the earlier (or later) stage, not that it
    does not exist (QA-14).
    """
    if len(query) < MIN_PICKER_CHARACTERS:
        return []
    stages = selectors.continuation_stage_labels(matter, request.user)
    already = {item.other.pk for item in selectors.confirmed_relations(matter, request.user)} | {
        matter.pk
    }
    found = search_matters(query=query, user=request.user, limit=PICKER_LIMIT + len(already) + 1)
    hits = [
        PickerHit(matter=result.matter, stage_label=stages.get(result.matter.pk, ""))
        for result in found
        if result.matter.pk in stages or result.matter.pk not in already
    ]
    return hits[:PICKER_LIMIT]


def section_context(
    request: HttpRequest,
    matter: Matter,
    *,
    open_suggestions: bool,
    include_hidden: bool,
    limit: int,
    query: str = "",
    notice: str = "",
    notice_is_error: bool = False,
) -> dict[str, Any]:
    # Two questions, and both have to be yes. `may_write_business_content` asks
    # whether this *person* may author content; `is_open` asks whether this
    # *file* still takes any. A closed Matter's section is a reading surface —
    # every row, its label, its date and its «Ava» are exactly as they were, and
    # what goes is the `Eemalda seos`, the `Eemalda` and the `Lisa` disclosure
    # holding the picker (R2-02 §9).
    #
    # Hiding is the courtesy, not the rule: the services refuse these writes
    # under the Matter lock whether or not a page ever offered them
    # (app/related_materials/services.py).
    can_write = may_write_business_content(request.user) and matter.is_open
    suggestions = None
    if open_suggestions:
        suggestions = engine.suggestions_for(
            matter, request.user, limit=limit, include_hidden=include_hidden
        )
    return {
        "matter": matter,
        "can_write": can_write,
        "related_materials": selectors.related_materials_for(matter, request.user),
        "suggestions": suggestions,
        "suggestions_open": open_suggestions,
        "hidden_shown": include_hidden,
        "suggestion_limit": limit,
        "picker_query": query if can_write else "",
        "picker_results": _picker_results(request, matter, query) if can_write and query else [],
        "notice": notice,
        "notice_is_error": notice_is_error,
        "empty_message": engine.EMPTY_MESSAGE,
        "max_limit": engine.MAX_LIMIT,
    }


def _after_write(
    request: HttpRequest, matter: Matter, notice: str, *, is_error: bool = False
) -> HttpResponse:
    """The section again, with suggestions open and a line saying what happened.

    An HTMX caller gets the fragment — 400 on a refused decision so the page
    swaps the explanation in rather than discarding it (static/js/app.js). A
    plain form gets a message and a redirect back to the section.
    """
    if is_htmx(request):
        context = section_context(
            request,
            matter,
            open_suggestions=True,
            include_hidden=_flag(request.POST, "peidetud"),
            limit=_limit(request.POST),
            notice=notice,
            notice_is_error=is_error,
        )
        return render(request, SECTION_TEMPLATE, context, status=400 if is_error else 200)
    (messages.error if is_error else messages.success)(request, notice)
    return redirect(reverse("matters:matter_detail", kwargs={"pk": matter.pk}) + SECTION_ANCHOR)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@login_required
@require_GET
def section(request: HttpRequest, pk: Any) -> HttpResponse:
    """The section, and the suggestions when asked for. Writes nothing."""
    matter = _visible_matter(request, pk)
    context = section_context(
        request,
        matter,
        open_suggestions=_flag(request.GET, "avatud"),
        include_hidden=_flag(request.GET, "peidetud"),
        limit=_limit(request.GET),
        query=clean_query(request.GET.get("q") or ""),
    )
    template = SECTION_TEMPLATE if is_htmx(request) else PAGE_TEMPLATE
    return render(request, template, context)


@login_required
@business_write_required
@require_GET
def picker(request: HttpRequest, pk: Any) -> HttpResponse:
    """Matters for «Lisa seotud teema». A write affordance, so writers only.

    And only on a file that still takes writes. The section does not render the
    control that opens this on a closed Matter, but the route is an address like
    any other (R2-02 §9).
    """
    matter = _visible_matter(request, pk)
    query = clean_query(request.GET.get("q") or "")
    return render(
        request,
        PICKER_TEMPLATE,
        {
            "matter": matter,
            "can_write": matter.is_open,
            "picker_query": query,
            "picker_results": _picker_results(request, matter, query),
            "hidden_shown": False,
            "suggestion_limit": engine.DEFAULT_LIMIT,
        },
    )


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


@login_required
@business_write_required
@require_http_methods(["POST"])
def link(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Seo teemaga», from a suggestion or from the picker: the same service.

    Refused for a stage of this Teema's continuation history (QA-14): the
    picker offers no control for one, and a crafted POST writes nothing — no
    relation that would only repeat the continuation, and `superseded_by` is
    never touched here in any case.
    """
    matter = _visible_matter(request, pk)
    other = _target_matter(request.user, request.POST.get("teema"))
    stage_label = selectors.continuation_stage_labels(matter, request.user).get(other.pk)
    if stage_label:
        which = "varasem" if stage_label == selectors.EARLIER_STAGE_LABEL else "hilisem"
        return _after_write(
            request,
            matter,
            f"See teema on juba selle teema {which} etapp; eraldi seost ei lisatud.",
            is_error=True,
        )
    try:
        _, created = services.link_related_matters(matter=matter, other=other, actor=request.user)
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    return _after_write(
        request, matter, "Teemad on seotud." if created else "Teemad olid juba seotud."
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def unlink(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Eemalda seos». Withdraws the relation; dismisses nothing."""
    matter = _visible_matter(request, pk)
    other = _target_matter(request.user, request.POST.get("teema"))
    try:
        removed = services.unlink_related_matters(matter=matter, other=other, actor=request.user)
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    return _after_write(request, matter, "Seos on eemaldatud." if removed else "Seost ei olnud.")


def _background_target(request: HttpRequest) -> dict[str, Any]:
    kind = request.POST.get("liik")
    value = request.POST.get("kandidaat")
    if kind == KIND_SUBMISSION:
        return {"submission": _target_submission(request.user, value)}
    if kind == KIND_ARCHIVE:
        return {"archive_binary": _target_binary(request.user, value)}
    raise Http404("Sellist materjali liiki ei ole.")


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_background(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Lisa taustmaterjaliks». Reads the source; writes only the selection."""
    matter = _visible_matter(request, pk)
    target = _background_target(request)
    try:
        if "submission" in target:
            _, created = services.add_background_submission(
                matter=matter, submission=target["submission"], actor=request.user
            )
        else:
            _, created = services.add_background_archive_material(
                matter=matter, binary=target["archive_binary"], actor=request.user
            )
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    notice = "Taustmaterjal on lisatud." if created else "See materjal on juba taustmaterjal."
    return _after_write(request, matter, notice)


@login_required
@business_write_required
@require_http_methods(["POST"])
def remove_background(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Eemalda» on a background row. Leaves any archive link exactly where it was."""
    matter = _visible_matter(request, pk)
    target = _background_target(request)
    try:
        removed = services.remove_background_material(matter=matter, actor=request.user, **target)
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    notice = "Taustmaterjal on eemaldatud." if removed else "Seda taustmaterjali ei olnud."
    return _after_write(request, matter, notice)


def _candidate_target(request: HttpRequest, matter: Matter) -> dict[str, Any]:
    """The candidate a dismissal or restore names, through the caller's own view."""
    kind = request.POST.get("liik")
    value = request.POST.get("kandidaat")
    if kind == KIND_MATTER:
        return {"candidate_matter": _target_matter(request.user, value)}
    if kind == KIND_SUBMISSION:
        return {"candidate_submission": _target_submission(request.user, value)}
    if kind == KIND_ARCHIVE:
        return {"candidate_archive_binary": _target_binary(request.user, value)}
    raise Http404("Sellist soovituse liiki ei ole.")


@login_required
@business_write_required
@require_http_methods(["POST"])
def dismiss(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Ei ole seotud». Durable for the Matter, reversible from «Näita peidetud»."""
    matter = _visible_matter(request, pk)
    candidate = _candidate_target(request, matter)
    try:
        services.dismiss_related_suggestion(matter=matter, actor=request.user, **candidate)
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    return _after_write(request, matter, "Soovitus on peidetud.")


@login_required
@business_write_required
@require_http_methods(["POST"])
def restore(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Taasta soovitus»: the candidate is eligible again."""
    matter = _visible_matter(request, pk)
    candidate = _candidate_target(request, matter)
    try:
        restored = services.restore_related_suggestion(
            matter=matter, actor=request.user, **candidate
        )
    except DomainError as error:
        return _after_write(request, matter, str(error), is_error=True)
    notice = "Soovitus on taastatud." if restored else "See soovitus ei olnud peidetud."
    return _after_write(request, matter, notice)


# ---------------------------------------------------------------------------
# `Uus teema` — earlier Matters that resemble what is being typed
# ---------------------------------------------------------------------------


def _uuid_list(values: list[str], *, limit: int = 40) -> list[uuid.UUID]:
    """The well-formed keys out of a request, and nothing else.

    A malformed one is dropped rather than refused: this route is answering a
    half-typed form, and a person who has selected nothing yet, or whose browser
    sent a blank option, should get the same silence as a person who has not
    started. The list is bounded because a request may name as many keys as it
    likes and the catalogues it resolves against are 21, 17 and 15 rows long.
    """
    keys: list[uuid.UUID] = []
    for value in values[:limit]:
        try:
            keys.append(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError):
            continue
    return keys


#: The `Uus teema` checkbox that links a suggested Matter to the one being
#: created (`matters.matter_create_views.matter_create`, owner's round 2026-10-07).
LINK_ON_CREATE_FIELD = "seo_teemaga"

#: The Matters chosen by hand through `Seo olemasoleva teemaga` on `Uus teema`
#: (docs/adr/0150 §3). A name of its own, so the suggestion cards' re-reads —
#: which post `seo_teemaga` back and forth — can never resurrect a choice
#: somebody removed from this list, nor drop one they made here.
LINK_ON_CREATE_CHOSEN_FIELD = "seo_teemaga_valitud"


def draft_picker_test_hits(user: Any, query: str) -> int:
    """How many TEST Teemad the query found that the picker leaves out (L-082, L-156).

    Said under the list, so a file somebody knows exists is not «not found».
    """
    from app.matters.enums import MatterDataClass

    if len(query) < MIN_PICKER_CHARACTERS:
        return 0
    found = search_matters(query=query, user=user, limit=PICKER_LIMIT)
    return sum(1 for result in found if result.matter.data_class == MatterDataClass.TEST)


def draft_picker_results(user: Any, query: str, *, exclude: set[uuid.UUID]) -> list[Matter]:
    """Matters a person filing `Uus teema` may link by hand. Read only.

    **The header search's own ranking and its own boundary** — `search_matters`
    resolves the reader's scope before it filters or ranks, so a restricted
    Matter they may not open is never a result, by title, by reference or by
    keyword (`visible_documents`, docs/adr/0038). No threshold: this is a
    search, not a suggestion, and finding the file the engine did not propose
    is its whole point (docs/adr/0150 §3).

    Real work only, as the suggestions are: `Uus teema` creates a REAL Matter,
    and the link service refuses a pair across the two classes anyway
    (`matters.intake.link_ticked_similar_matters`). Already chosen ones are left
    out, so a result can be picked once.
    """
    from app.matters.enums import MatterDataClass

    if len(query) < MIN_PICKER_CHARACTERS:
        return []
    found = search_matters(query=query, user=user, limit=PICKER_LIMIT + len(exclude) + 4)
    results = [
        result.matter
        for result in found
        if result.matter.pk not in exclude and result.matter.data_class == MatterDataClass.REAL
    ]
    return results[:PICKER_LIMIT]


@login_required
@business_write_required
@require_GET
def draft_picker(request: HttpRequest) -> HttpResponse:
    """`Seo olemasoleva teemaga` on `Uus teema`: search, and choose by hand.

    Writes nothing. Choosing a result adds it to the form; the link is made by
    `matter_create`, in the transaction that creates the Teema, and not before
    (docs/adr/0150 §3). `business_write_required`, like `picker`: it serves a
    write affordance, and only somebody who may create a Teema can use it.
    """
    query = clean_query(request.GET.get("q") or "")
    exclude = set(_uuid_list(request.GET.getlist(LINK_ON_CREATE_CHOSEN_FIELD), limit=50))
    return render(
        request,
        DRAFT_PICKER_TEMPLATE,
        {
            "picker_query": query,
            "picker_results": draft_picker_results(request.user, query, exclude=exclude),
            "picker_test_hits": draft_picker_test_hits(request.user, query),
            "too_short": 0 < len(query) < MIN_PICKER_CHARACTERS,
        },
    )


@login_required
@require_POST
def draft_suggestions(request: HttpRequest) -> HttpResponse:
    """Earlier Matters resembling the `Uus teema` form as it stands. Read only.

    **POST, and it still writes nothing** — no draft Matter, no dismissal, no
    audit event, no `last_recommended_at`. The five fields that decide the
    answer arrive in the body, the engine reads them, and the answer is a
    fragment of cards. Nothing about this request touches the form: the
    fragment replaces one region and names no control, so a value being typed
    cannot be swapped out from under the person typing it (docs/adr/0087 §4).

    It was a GET, and a GET puts its parameters in the address — which every
    access log, proxy and browser history writes down. The page sent the whole
    form that way, the private `Märkmed` and the CSRF token among it, and a long
    `Lühikokkuvõte` made the address longer than the server accepts (ENG-026).
    The method is POST so the form stays in the body, and the page names the
    five parameters it may send (docs/adr/0108). The only thing POST changes
    here is where the values travel: this route writes nothing, and a test
    counts every statement it runs.

    Not `business_write_required`, unlike `picker`. This proposes nothing to
    write — there is no `Lisa` here and no Matter to add anything to — so it is
    ordinary reading and anybody who may read Matters may read it. What they may
    read is the whole boundary: the engine's pools start at
    `Matter.objects.visible_to(request.user)`, so a crafted request naming a
    ministry that only appears on restricted files gets an empty list, exactly
    as an honest one would.

    The form's own values are **not** echoed back into the response, so this
    route cannot be used to reflect content, and the parameters it does read are
    resolved against reference vocabularies rather than trusted.
    """
    answers = request.POST
    profile = engine.build_draft_profile(
        title=answers.get("title") or "",
        summary=answers.get("brief_summary") or "",
        area_ids=_uuid_list(answers.getlist("policy_areas")),
        instrument_ids=_uuid_list(answers.getlist("legal_instruments")),
        organisation_ids=[
            *_uuid_list(answers.getlist("source_organisations")),
            *_uuid_list([answers.get("addressee_organisation") or ""]),
        ],
    )
    suggestions = engine.suggestions_for_draft(profile, request.user)
    # The suggestions somebody has ticked to link (`seo_teemaga`) stay ticked
    # when the list is re-read as they type; a ticked one the new answer no
    # longer shows is carried as a hidden value, so typing never silently
    # drops a link somebody chose (owner's round, 2026-10-07).
    selected = set(_uuid_list(answers.getlist(LINK_ON_CREATE_FIELD)))
    shown = {item.matter.pk for item in suggestions}
    return render(
        request,
        DRAFT_TEMPLATE,
        {
            "draft_suggestions": suggestions,
            "selected_links": selected,
            "kept_links": sorted(str(pk) for pk in selected - shown),
        },
    )

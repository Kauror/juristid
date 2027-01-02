"""«Anna üle»: hand many Teemad to one colleague at once (owner, 2026-12-14).

When somebody leaves or goes on holiday, their open Teemad move to a colleague,
and that was one header control per Teema. Since UI cleanup item 16 (KO
16.12.2026) the Teemad are ticked in the register itself and «Anna üle…» opens
«Kellele» on the register's selection bar; this is the POST behind it. The
separate page that listed every Teema with a tick is gone, and its address
returns to the register with the same narrowing.

**Nothing new is decided here.** Each Teema goes through `assign_matter`, the one
service the header's «Vastutaja» and the register's «Määra ▾» use: the same
`work.assign` permission, the same «who may receive work» rule, the same lock,
the same change event and «Uus asi» notice, the open step that follows the
owner moving with it. A Teema the service refuses — the owner Lovable holds on
a synchronised Teema, one deleted meanwhile — is left as it is and named in the
answer; the others are not rolled back because of it, since each hand-over is
its own fact (one transaction per Teema).

**Nothing a reader may not open is ever accepted.** The ticked ids are resolved
again through `visible_to`; «Vali kõik N» (`koik`) sends no ids at all, and the
whole narrowing — the search word, the status default and every filter — is read
again from the register address by the pipeline the page itself counted with
(`app.matters.register_selection`).
"""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from app.accounts.selectors import assignable_business_users
from app.core.authorization import distinct_if_fans_out, may_assign_work
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters.assignment_services import assign_matter
from app.matters.models import Matter
from app.matters.register_selection import selection_from
from app.matters.source_ownership import SourceOwnedRefusal

#: How many Teemad one hand-over lists and accepts. A person's whole desk fits
#: many times over; a register of every Teema does not belong on one form.
HANDOVER_LIMIT = 300

#: The register parameters that are presentation, not narrowing.
_PRESENTATION = ("leht", "kaupa", "veerud", "jarjestus")

NOT_PERMITTED = "Sul ei ole õigust teemasid üle anda."
REVIEW_NOT_PERMITTED = "Sul ei ole õigust teemasid vastutajale saata."
NO_RECIPIENT = "Vali, kellele teemad üle anda."
NOTHING_CHOSEN = "Ühtegi teemat ei olnud valitud."
SOURCE_OWNED = "vastutajat muudetakse Lovable'is"


def _narrowing(params: Any) -> QueryDict:
    """The register address without paging, page size, columns or sort."""
    narrowed = params.copy()
    for name in _PRESENTATION:
        narrowed.pop(name, None)
    return narrowed


def _register_url(query: str) -> str:
    register = reverse("matters:matter_list")
    return f"{register}?{query}" if query else register


def _recipient(raw: str) -> Any:
    for person in assignable_business_users():
        if str(person.pk) == raw:
            return person
    return None


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def bulk_handover(request: HttpRequest) -> HttpResponse:
    """POST: hand the ticked Teemad over. GET: back to the register, same narrowing."""
    if request.method != "POST":
        return HttpResponseRedirect(_register_url(request.GET.urlencode()))
    if not may_assign_work(request.user):
        raise Http404(NOT_PERMITTED)
    return _hand_over(request)


def _back_query(request: HttpRequest) -> str:
    # The register address the selection was made on: the bar sends `paring`.
    return str(request.POST.get("paring", request.POST.get("tagasi", "")))


def _selection(request: HttpRequest, back_query: str) -> tuple[list[Matter], int]:
    """The ticked Teemad (or «Vali kõik»'s whole narrowing), through `visible_to`."""
    population = Matter.objects.visible_to(request.user)
    if request.POST.get("koik"):
        selection = selection_from(request.user, _narrowing(QueryDict(back_query)))
        population, _echo = selection.filtered(selection.searched(population))
        population = distinct_if_fans_out(population)
    else:
        # Cut below, with the count, so the answer says how many were left out.
        chosen = request.POST.getlist("teemad")
        population = population.filter(pk__in=[value for value in chosen if _is_uuid(value)])
    # Closed archive pages are nobody's work, however they were ticked (docs/adr/0285).
    population = population.filter(deleted_at__isnull=True).without_onenote_archive()
    population = population.order_by("title", "pk")
    return list(population.select_related("owner")[:HANDOVER_LIMIT]), population.count()


def _hand_over(request: HttpRequest) -> HttpResponse:
    back_query = _back_query(request)
    back = _register_url(back_query)
    recipient = _recipient(str(request.POST.get("owner", "")))
    if recipient is None:
        messages.error(request, NO_RECIPIENT)
        return HttpResponseRedirect(back)
    matters, total = _selection(request, back_query)
    if not matters:
        messages.error(request, NOTHING_CHOSEN)
        return HttpResponseRedirect(back)

    moved: list[Matter] = []
    already: list[Matter] = []
    refused: list[tuple[Matter, str]] = []
    for matter in matters:
        if matter.owner_id == recipient.pk:
            already.append(matter)
            continue
        try:
            with transaction.atomic():
                assign_matter(matter=matter, owner=recipient, actor=request.user)
        except SourceOwnedRefusal:
            refused.append((matter, SOURCE_OWNED))
        except DomainError as error:
            refused.append((matter, str(error)))
        else:
            moved.append(matter)

    name = recipient.get_short_name()
    if moved:
        messages.success(
            request,
            f"{len(moved)} teema{'' if len(moved) == 1 else 't'} anti üle: "
            f"vastutaja on nüüd {name}.",
        )
    if already:
        messages.info(request, f"{len(already)} oli juba {name} vastutusel.")
    if refused:
        listed = "; ".join(f"«{matter.title}» ({reason})" for matter, reason in refused[:10])
        more = f" ja veel {len(refused) - 10}" if len(refused) > 10 else ""
        messages.error(request, f"Üle ei antud {len(refused)}: {listed}{more}.")
    if total > len(matters):
        left = total - len(matters)
        messages.info(request, f"Korraga antakse üle kuni {HANDOVER_LIMIT}; {left} jäi alles.")
    return HttpResponseRedirect(back)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def bulk_review(request: HttpRequest) -> HttpResponse:
    """«Saada vastutajale» (owner, 17.12.2026; first «Vaata üle»): each ticked Teema's owner is
    asked to look at it.

    The same people as «Anna üle» (`may_assign_work`: whoever hands out the
    work), the same selection rules. GET: back to the register.
    """
    from app.notifications.review_requests import request_review

    if request.method != "POST":
        return HttpResponseRedirect(_register_url(request.GET.urlencode()))
    if not may_assign_work(request.user):
        raise Http404(REVIEW_NOT_PERMITTED)
    back_query = _back_query(request)
    back = _register_url(back_query)
    matters, total = _selection(request, back_query)
    if not matters:
        messages.error(request, NOTHING_CHOSEN)
        return HttpResponseRedirect(back)
    result = request_review(matters, actor=request.user)
    if result.sent:
        people = result.owners
        messages.success(
            request,
            f"Teavitus saadeti {len(result.sent)} teema "
            f"vastutaja{'le' if people == 1 else 'tele'}.",
        )
    skipped = [
        (result.already, "vastutajal on see teavitus juba ootel"),
        (result.no_owner, "vastutajata"),
        (result.own, "sinu enda teema"),
        (result.closed, "suletud"),
    ]
    for group, reason in skipped:
        if group:
            messages.info(request, f"Saatmata {len(group)}: {reason}.")
    if total > len(matters):
        messages.info(
            request, f"Korraga kuni {HANDOVER_LIMIT}; {total - len(matters)} jäi saatmata."
        )
    return HttpResponseRedirect(back)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True

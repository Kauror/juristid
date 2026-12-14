"""«Anna üle»: hand many Teemad to one colleague at once (owner, 2026-12-14).

When somebody leaves or goes on holiday, their open Teemad move to a colleague,
and that was one header control per Teema. This takes the Teemad register's
current narrowing — typically «Vastutaja: Marko, Avatud» — lists every Teema in
it with a tick, and hands the ticked ones to the person chosen, in one POST.

**Nothing new is decided here.** Each Teema goes through `assign_matter`, the one
service the header's «Vastutaja» and the register's «Määra ▾» use: the same
`work.assign` permission, the same «who may receive work» rule, the same lock,
the same change event and «Uus asi» notice, the open step that follows the
owner moving with it. A Teema the service refuses — the owner Lovable holds on
a synchronised Teema, one deleted meanwhile — is left as it is and named in the
answer; the others are not rolled back because of it, since each hand-over is
its own fact (one transaction per Teema).

**The list is the register's own** (`register_population`), so the Teemad on
this page are exactly the ones the register showed for the same address, and
nothing a reader may not open is ever listed or accepted: the POST resolves
every id again through `visible_to`.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from app.accounts.selectors import assignable_business_users
from app.core.authorization import may_assign_work
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters.models import Matter
from app.matters.register_filters import register_population
from app.matters.services import assign_matter
from app.matters.source_ownership import SourceOwnedRefusal, ownership_by_matter

#: How many Teemad one hand-over lists and accepts. A person's whole desk fits
#: many times over; a register of every Teema does not belong on one form.
HANDOVER_LIMIT = 300

#: The register parameters that are presentation, not narrowing.
_PRESENTATION = ("leht", "kaupa", "veerud", "jarjestus")

NOT_PERMITTED = "Sul ei ole õigust teemasid üle anda."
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
    """GET: the register's current Teemad, ticked. POST: hand the ticked ones over."""
    if not may_assign_work(request.user):
        raise Http404(NOT_PERMITTED)
    if request.method == "POST":
        return _hand_over(request)

    narrowing = _narrowing(request.GET)
    population = (
        register_population(request.user, narrowing)
        .filter(deleted_at__isnull=True)
        .select_related("owner")
        .order_by("title", "pk")
    )
    total = population.count()
    matters = list(population[:HANDOVER_LIMIT])
    owned = ownership_by_matter(matters)
    rows = [
        {
            "matter": matter,
            "locked": owned.get(matter.pk) is not None and owned[matter.pk].locks("owner"),
        }
        for matter in matters
    ]
    return render(
        request,
        "matters/bulk_handover.html",
        {
            "rows": rows,
            "total": total,
            "shown": len(rows),
            "movable": sum(1 for row in rows if not row["locked"]),
            "limit": HANDOVER_LIMIT,
            "people": list(assignable_business_users()),
            "back_query": narrowing.urlencode(),
            "register_url": _register_url(request.GET.urlencode()),
        },
    )


def _hand_over(request: HttpRequest) -> HttpResponse:
    back_query = str(request.POST.get("tagasi", ""))
    back = _register_url(_narrowing(QueryDict(back_query)).urlencode())
    recipient = _recipient(str(request.POST.get("owner", "")))
    if recipient is None:
        messages.error(request, NO_RECIPIENT)
        return HttpResponseRedirect(
            f"{reverse('matters:bulk_handover')}?{back_query}" if back_query else back
        )
    chosen = request.POST.getlist("teemad")[:HANDOVER_LIMIT]
    matters = list(
        Matter.objects.visible_to(request.user)
        .filter(pk__in=[value for value in chosen if _is_uuid(value)], deleted_at__isnull=True)
        .order_by("title", "pk")
    )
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
    return HttpResponseRedirect(back)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True

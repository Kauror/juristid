"""Haldus → Ootab otsust: every prepared suggestion waiting for a person (docs/adr/0283).

One list, one row route and one route for «Kinnita valitud». What the rows are and what an
answer does is `app.haldus.waiting`. An htmx press gets back the rows it changed and the new
counts; without htmx the same press redirects to the list it was made from.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import groupby
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Page, Paginator
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.html import format_html_join
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.core.authorization import may_write_business_content
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.middleware import is_htmx
from app.core.request_params import digits_or_none, uuid_or_none
from app.haldus import waiting
from app.haldus.views import _context, _require

NOT_FOUND = "Ettepanekut ei leitud."
STATES = (
    (waiting.OPEN, "Ootab otsust"),
    (waiting.PARKED, waiting.UNSURE_LABEL),
    (waiting.DONE, "Otsustatud"),
)
UNCLEAR = "ei-selgu"
MOST_LEFT = 10_000


class _Pages(Paginator):
    """The pages of a list that grows shorter while it is worked through.

    ``left`` is how many rows the person has answered on the pages before this one
    (`static/js/ootab-otsust.js` keeps the count): what waits has moved up by that many, and
    each page starts so much earlier, so none is passed over (docs/adr/0283).
    """

    def __init__(self, rows: Any, per_page: int, left: int) -> None:
        super().__init__(rows, per_page)
        self.left = left

    @cached_property
    def num_pages(self) -> int:
        if not self.count:
            return 1
        return -(-(self.count + self.left) // self.per_page)

    def page(self, number: Any) -> Page:
        number = self.validate_number(number)
        start = max((number - 1) * self.per_page - self.left, 0)
        return Page(self.object_list[start : start + self.per_page], number, self)


def _kind(key: str) -> waiting.Kind:
    for kind in waiting.kinds_on():
        if kind.key == key:
            return kind
    raise Http404(NOT_FOUND)


def _filters(source: Any, kinds: list[waiting.Kind]) -> dict[str, str]:
    keys = [kind.key for kind in kinds]
    kind = str(source.get("liik", "") or "")
    state = str(source.get("olek", "") or "")
    year = digits_or_none(source.get("aasta"), minimum=1, maximum=9999)
    owner = uuid_or_none(str(source.get("jurist", "") or ""))
    page = digits_or_none(source.get("leht"), minimum=1)
    left = digits_or_none(source.get("nihe"), minimum=1, maximum=MOST_LEFT)
    return {
        "liik": kind if kind in keys else (keys[0] if keys else ""),
        "olek": state if state in dict(STATES) else waiting.OPEN,
        "aasta": str(year) if year else "",
        "jurist": str(owner) if owner else "",
        "pakub": str(source.get("pakub", "") or "")[:16],
        "leht": str(page) if page else "",
        "nihe": str(left) if left else "",
    }


def _query(chosen: dict[str, str]) -> str:
    return urlencode(
        {
            key: value
            for key, value in chosen.items()
            if value and (key, value) != ("olek", waiting.OPEN)
        }
    )


def _groups(rows: Iterable[waiting.Row]) -> list[dict[str, Any]]:
    """The page's rows under their Teema and opinion, or under the value they share."""
    found = []
    for _, members in groupby(rows, key=lambda row: row.group):
        held = list(members)
        found.append({"head": held[0], "rows": held, "tickable": any(row.tickable for row in held)})
    return found


def _counts(request: HttpRequest, kinds: list[waiting.Kind]) -> dict[str, Any]:
    numbers = [waiting.count(request.user, kind) for kind in kinds]
    tabs = [
        {"key": kind.key, "label": kind.label, "count": waiting.thousands(number)}
        for kind, number in zip(kinds, numbers, strict=True)
    ]
    return {"tabs": tabs, "total": waiting.thousands(sum(numbers))}


@never_cache
@login_required
@require_http_methods(["GET"])
def waiting_list(request: HttpRequest) -> HttpResponse:
    _require(request, "ootab_otsust")
    kinds = waiting.kinds_on()
    chosen = _filters(request.GET, kinds)
    kind = next(k for k in kinds if k.key == chosen["liik"])
    base = kind.listed(request.user, chosen["olek"])
    plain = base.order_by()
    years = [
        year
        for year in plain.values_list(kind.year_field, flat=True)
        .distinct()
        .order_by(f"-{kind.year_field}")
        if year
    ]
    # A filter in the address stays on offer after its last row is answered: the select would
    # say «Kõik» while the list is still narrowed.
    if chosen["aasta"] and int(chosen["aasta"]) not in years:
        years = sorted([*years, int(chosen["aasta"])], reverse=True)
    shown = Q(pk__in=plain.values(kind.owner_field))
    if chosen["jurist"]:
        shown |= Q(pk=chosen["jurist"])
    owners = get_user_model().objects.filter(shown).order_by("display_name")
    offers = kind.varied and chosen["olek"] != waiting.DONE
    rows = base
    if chosen["aasta"]:
        rows = rows.filter(**{kind.year_field: int(chosen["aasta"])})
    if chosen["jurist"]:
        rows = kind.of_owner(rows, chosen["jurist"])
    choices = [*kind.answers, (UNCLEAR, "Ei selgu")]
    if offers and chosen["pakub"] in dict(choices):
        rows = kind.suggesting(rows, chosen["pakub"])
    else:
        chosen["pakub"] = ""
    page = _Pages(rows, kind.page_size, int(chosen["nihe"] or 0)).get_page(chosen["leht"] or 1)
    drawn = kind.rows(request.user, list(page.object_list))
    query = _query({**chosen, "leht": ""})
    return render(
        request,
        "haldus/waiting.html",
        _context(
            request,
            "ootab_otsust",
            kind=kind,
            filters=chosen,
            states=STATES,
            years=years,
            owners=owners,
            suggestions=choices if offers else [],
            groups=_groups(drawn),
            page=page,
            query_string=query,
            back=_query(chosen),
            may_answer=may_write_business_content(request.user),
            elsewhere=waiting.elsewhere(request),
            **_counts(request, kinds),
        ),
    )


def _back(request: HttpRequest) -> HttpResponseRedirect:
    """The list the press was made from: its own filters, read again and never trusted."""
    source = QueryDict(str(request.POST.get("tagasi_paring", "") or "")[:500])
    query = _query(_filters(source, waiting.kinds_on()))
    url = reverse("haldus:waiting")
    return HttpResponseRedirect(f"{url}?{query}" if query else url)


def _row_html(request: HttpRequest, kind: waiting.Kind, pk: Any, **extra: Any) -> str:
    """One row as it stands now; a row that waits no more and nobody answered is one line."""
    row = kind.find(request.user, pk)
    context = {
        "kind": kind,
        "row": row,
        "pk": pk,
        "may_answer": True,
        "back": str(request.POST.get("tagasi_paring", "") or "")[:500],
        **extra,
    }
    return render_to_string("haldus/_waiting_row.html", context, request=request)


def _answered(request: HttpRequest, rows: list[str], said: str = "") -> HttpResponse:
    """The changed rows, with the counts beside them."""
    context = {**_counts(request, waiting.kinds_on()), "said": said}
    counts = render_to_string("haldus/_waiting_counts.html", context, request=request)
    return HttpResponse("".join(rows) + counts)


@never_cache
@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def row(request: HttpRequest, kind: str, pk: Any) -> HttpResponse:
    """GET: the row again, with ``?muuda=1`` its «Muuda» open. POST: one press on it."""
    _require(request, "ootab_otsust")
    chosen = _kind(kind)
    if not chosen.exists(request.user, pk):
        raise Http404(NOT_FOUND)
    if request.method == "GET":
        found = chosen.find(request.user, pk)
        extra: dict[str, Any] = {"back": str(request.GET.get("tagasi_paring", ""))[:500]}
        if request.GET.get("muuda") and found is not None and not found.answer:
            extra["form"] = chosen.form(request.user, chosen.item(request.user, pk), found)
        return HttpResponse(_row_html(request, chosen, pk, **extra))
    action = str(request.POST.get("otsus", "") or "")
    refused = ""
    try:
        waiting.act(
            request.user, chosen, pk, str(request.POST.get("nahtud", "")), action, request.POST
        )
    except DomainError as refusal:
        refused = str(refusal)
    if not is_htmx(request):
        if refused:
            messages.error(request, refused)
        return _back(request)
    folded = action == waiting.UNSURE and not refused
    kept: dict[str, Any] = {}
    if refused and action == waiting.SAVE:
        # What was typed stays, also when somebody else has answered the row meanwhile.
        found = chosen.find(request.user, pk)
        if found is not None:
            form = chosen.form(request.user, chosen.item(request.user, pk), found)
            kept["form"] = chosen.typed(form, request.POST)
    row_html = _row_html(request, chosen, pk, refused=refused, folded=folded, **kept)
    return _answered(request, [row_html])


@never_cache
@login_required
@business_write_required
@require_http_methods(["POST"])
def confirm(request: HttpRequest, kind: str) -> HttpResponse:
    """«Kinnita valitud»: each ticked row on its own, as suggested. A row that changed, was
    answered meanwhile or must be answered alone is left as it is and named so."""
    _require(request, "ootab_otsust")
    chosen = _kind(kind)
    picked: dict[Any, str] = {}
    for value in request.POST.getlist("rida"):
        key, _, token = str(value).partition(":")
        pk = uuid_or_none(key)
        if pk is not None:
            picked[pk] = token
    if not picked or len(picked) > chosen.page_size:
        raise Http404(NOT_FOUND)
    left: dict[Any, str] = {}
    for pk, token in picked.items():
        try:
            waiting.confirm(request.user, chosen, pk, token)
        except DomainError as refusal:
            left[pk] = str(refusal)
    said = f"Kinnitatud: {len(picked) - len(left)}."
    if left:
        said += f" Vahele jäi: {len(left)}."
    if not is_htmx(request):
        (messages.warning if left else messages.success)(request, said)
        return _back(request)
    rows = [
        _row_html(request, chosen, pk, refused=left.get(pk, ""), swapped=True)
        for pk in picked
        if chosen.exists(request.user, pk)
    ]
    return _answered(request, rows, said)


@never_cache
@login_required
@business_write_required
@require_http_methods(["GET"])
def teemad(request: HttpRequest) -> HttpResponse:
    """The Teemad offered under «Muuda» of a news article, as they are typed: a part of the
    page, so opened by itself it is the page."""
    _require(request, "ootab_otsust")
    if not is_htmx(request):
        return HttpResponseRedirect(reverse("haldus:waiting"))
    said = str(request.GET.get("teema", "") or "")[:200]
    names = waiting.teemad_like(request.user, said)
    return HttpResponse(format_html_join("", '<option value="{}"></option>', ((n,) for n in names)))

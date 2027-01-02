"""«Muud tööd»: the list, one page and its forms (docs/adr/0290).

Server-rendered whole pages. Which form is open on a page is in its address
(`?lisa=<year>`, `?rida=<row>`, `?aasta=<year>`), so it works without scripting and a
refused save comes back with everything typed.
"""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from app.core.authorization import may_write_business_content
from app.core.client_ip import client_ip
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.documents.models import Document
from app.matters.deletion import (
    DELETION_CONFIRMATION_STALE,
    DeletionConfirmationStale,
    may_delete_permanently,
    permanently_delete_matter,
    plan_matter_deletion,
    record_refused_deletion,
)
from app.matters.enums import MatterDataClass
from app.matters.form_fields import assignable_users
from app.matters.models import Matter, MatterSaveOnce
from app.other_work import selectors, services
from app.other_work.forms import (
    EditRowForm,
    NewWorkForm,
    NewYearRowForm,
    RowForm,
    WorkForm,
    YearForm,
)
from app.other_work.models import OtherWorkRow, OtherWorkYear
from app.related_materials.views import LINK_ON_CREATE_CHOSEN_FIELD

#: `?lisa=` for the files of the whole series, and for a new year.
ALL_YEARS = "koik"
NEW_YEAR = "uus"


def _work(request: HttpRequest, pk: Any) -> Matter:
    return get_object_or_404(selectors.visible_works(request.user).select_related("owner"), pk=pk)


def _here(work: Matter, *, anchor: str = "", **query: str) -> str:
    address = reverse("other_work:detail", kwargs={"pk": work.pk})
    if query:
        address += f"?{urlencode(query)}"
    return f"{address}#{anchor}" if anchor else address


def _token(request: HttpRequest) -> uuid.UUID | None:
    try:
        return uuid.UUID(request.POST.get("salvestus") or "")
    except ValueError:
        return None


def _chosen_topics(request: HttpRequest) -> list[Matter]:
    """The Teemad picked in the form, as far as this person may open them."""
    wanted: list[uuid.UUID] = []
    for value in request.POST.getlist(LINK_ON_CREATE_CHOSEN_FIELD)[:50]:
        try:
            wanted.append(uuid.UUID(value))
        except ValueError:
            continue
    return list(
        Matter.objects.visible_to(request.user).filter(
            pk__in=wanted, data_class=MatterDataClass.REAL
        )
    )


# -- the list -------------------------------------------------------------------------


@login_required
@require_GET
def work_list(request: HttpRequest) -> HttpResponse:
    query = (request.GET.get("otsi") or "").strip()[:200]
    return render(
        request,
        "other_work/list.html",
        {
            "nav_active": "teemad",
            "owners": list(assignable_users()),
            "lines": selectors.work_lines(request.user, query),
            "query": query,
            "other_work_count": selectors.visible_works(request.user).count(),
            "can_write": may_write_business_content(request.user),
        },
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def work_create(request: HttpRequest) -> HttpResponse:
    form = NewWorkForm(request.POST or None, viewer=request.user)
    chosen = _chosen_topics(request) if request.method == "POST" else []
    if request.method == "POST" and form.is_valid():
        token = _token(request)
        try:
            work = services.create_work(
                title=form.cleaned_data["title"],
                owner=form.cleaned_data["owner"],
                year=form.cleaned_data["year"],
                related=chosen,
                actor=request.user,
                once_token=token,
            )
        except services.AlreadySaved as error:
            # The page the first press made, not a second one.
            messages.info(request, str(error))
            spent = MatterSaveOnce.objects.filter(token=str(token)).values("matter")
            first = selectors.visible_works(request.user).filter(pk__in=spent).first()
            return redirect(_here(first) if first else reverse("other_work:list"))
        except DomainError as error:
            form.add_error(None, str(error))
        else:
            return redirect(_here(work))
    return render(
        request,
        "other_work/form.html",
        {
            "nav_active": "teemad",
            "form": form,
            "related_chosen": chosen,
            "token": _token(request) or uuid.uuid4(),
        },
        status=400 if form.errors else 200,
    )


# -- one page -------------------------------------------------------------------------


def _year(work: Matter, key: Any) -> OtherWorkYear:
    try:
        return get_object_or_404(OtherWorkYear, matter=work, pk=uuid.UUID(str(key)))
    except ValueError as error:
        raise Http404 from error


def _row(work: Matter, key: Any) -> OtherWorkRow:
    try:
        return get_object_or_404(
            OtherWorkRow.objects.select_related("year", "matter"),
            matter=work,
            pk=uuid.UUID(str(key)),
        )
    except ValueError as error:
        raise Http404 from error


def _render_page(
    request: HttpRequest,
    work: Matter,
    *,
    adding: str = "",
    row: OtherWorkRow | None = None,
    year: OtherWorkYear | None = None,
    form: Any = None,
    removing: list[str] | None = None,
    relating: bool = False,
    chosen: list[Matter] | None = None,
    error: str = "",
    status: int = 200,
) -> HttpResponse:
    """The page with at most one form open on it. ``form`` is the refused one, if any."""
    can_write = may_write_business_content(request.user)
    can_add = can_write and work.is_open
    filename = (request.GET.get("otsi") or "").strip()[:200]
    opened = adding
    if row is not None:
        opened = str(row.year_id or ALL_YEARS)
    elif year is not None:
        opened = str(year.pk)
    page = selectors.work_page(
        work, request.user, filename=filename, opened=opened or request.GET.get("ava", "")
    )
    if form is None and can_add:
        if adding == NEW_YEAR:
            form = NewYearRowForm(initial={"new_year": page.next_year})
        elif adding:
            form = RowForm()
        elif row is not None:
            form = EditRowForm(row=row)
        elif year is not None:
            form = YearForm(initial={"label": year.label})
    return render(
        request,
        "other_work/detail.html",
        {
            "nav_active": "teemad",
            "work": work,
            "owners": list(assignable_users()),
            "page": page,
            "filename": filename,
            "can_write": can_write,
            "can_add": can_add,
            "can_delete": may_delete_permanently(request.user),
            "adding": adding if can_add else "",
            "editing_row": row.pk if row is not None and can_add else None,
            "editing_year": year.pk if year is not None and can_add else None,
            "form": form,
            "removing": removing or [],
            "related": selectors.related_topics(work, request.user),
            "relating": relating and can_add,
            "related_chosen": chosen or [],
            "error": error,
            "token": _token(request) or uuid.uuid4(),
        },
        status=status,
    )


@login_required
@require_GET
def work_detail(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    adding = request.GET.get("lisa") or ""
    row = year = None
    if may_write_business_content(request.user) and work.is_open:
        if adding and adding not in (ALL_YEARS, NEW_YEAR):
            adding = str(_year(work, adding).pk)
        elif request.GET.get("rida"):
            row = _row(work, request.GET["rida"])
        elif request.GET.get("aasta"):
            year = _year(work, request.GET["aasta"])
    return _render_page(
        request, work, adding=adding, row=row, year=year, relating="seo" in request.GET
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def work_edit(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    if not work.is_open:
        return redirect(_here(work))
    form = WorkForm(
        request.POST or None,
        viewer=request.user,
        work=work,
        initial={"title": work.title, "owner": work.owner_id},
    )
    if request.method == "POST" and form.is_valid():
        try:
            services.update_work(
                work=work,
                title=form.cleaned_data["title"],
                owner=form.cleaned_data.get("owner") if "owner" in form.fields else work.owner,
                actor=request.user,
            )
        except DomainError as error:
            form.add_error(None, str(error))
        else:
            return redirect(_here(work))
    return render(
        request,
        "other_work/form.html",
        {"nav_active": "teemad", "form": form, "work": work},
        status=400 if form.errors else 200,
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def work_end(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    try:
        services.end_work(work=work, actor=request.user)
    except DomainError as error:
        messages.error(request, str(error))
    return redirect(_here(work))


@login_required
@business_write_required
@require_http_methods(["POST"])
def work_reopen(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    services.reopen_work(work=work, actor=request.user)
    return redirect(_here(work))


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def work_delete(request: HttpRequest, pk: Any) -> HttpResponse:
    """The same act, right and confirmation as «Kustuta teema» (docs/adr/0165)."""
    trace = {
        "ip_address": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", ""),
    }
    if not may_delete_permanently(request.user):
        if request.method == "POST":
            record_refused_deletion(actor=request.user, matter_id=pk, **trace)
        raise PermissionDenied
    work = _work(request, pk)
    error, status = "", 200
    if request.method == "POST":
        try:
            permanently_delete_matter(
                matter=work,
                actor=request.user,
                confirmation=request.POST.get("confirm_digest", ""),
                **trace,
            )
        except DeletionConfirmationStale:
            error, status = DELETION_CONFIRMATION_STALE, 409
        except DomainError as refusal:
            error, status = str(refusal), 400
        else:
            messages.success(request, "Töö kustutati.")
            return redirect("other_work:list")
    page = selectors.work_page(work, request.user)
    return render(
        request,
        "other_work/delete.html",
        {
            "nav_active": "teemad",
            "work": work,
            "plan": plan_matter_deletion(work),
            "files": sum(section.files for section in page.sections),
            "error": error,
        },
        status=status,
    )


# -- related topics -------------------------------------------------------------------


@login_required
@business_write_required
@require_http_methods(["POST"])
def relate(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    chosen = _chosen_topics(request)
    try:
        services.relate(work=work, others=chosen, actor=request.user)
    except DomainError as error:
        return _render_page(
            request, work, relating=True, chosen=chosen, error=str(error), status=400
        )
    return redirect(_here(work))


@login_required
@business_write_required
@require_http_methods(["POST"])
def unrelate(request: HttpRequest, pk: Any, other_id: Any) -> HttpResponse:
    work = _work(request, pk)
    other = get_object_or_404(Matter.objects.visible_to(request.user), pk=other_id)
    try:
        services.unrelate(work=work, other=other, actor=request.user)
    except DomainError as error:
        return _render_page(request, work, error=str(error), status=400)
    return redirect(_here(work))


# -- years ----------------------------------------------------------------------------


@login_required
@business_write_required
@require_http_methods(["POST"])
def year_edit(request: HttpRequest, pk: Any, year_id: Any) -> HttpResponse:
    work = _work(request, pk)
    year = _year(work, year_id)
    form = YearForm(request.POST)
    if form.is_valid():
        try:
            services.rename_year(year=year, label=form.cleaned_data["label"], actor=request.user)
        except DomainError as error:
            form.add_error("label", str(error))
        else:
            return redirect(_here(work, ava=str(year.pk)))
    return _render_page(request, work, year=year, form=form, status=400)


@login_required
@business_write_required
@require_http_methods(["POST"])
def year_remove(request: HttpRequest, pk: Any, year_id: Any) -> HttpResponse:
    work = _work(request, pk)
    try:
        services.remove_year(year=_year(work, year_id), actor=request.user)
    except DomainError as error:
        return _render_page(request, work, error=str(error), status=400)
    return redirect(_here(work))


# -- rows -----------------------------------------------------------------------------


@login_required
@business_write_required
@require_http_methods(["POST"])
def row_add(request: HttpRequest, pk: Any) -> HttpResponse:
    work = _work(request, pk)
    adding = request.POST.get("lisa") or ALL_YEARS
    is_new_year = adding == NEW_YEAR
    year = None if adding in (ALL_YEARS, NEW_YEAR) else _year(work, adding)
    form = (NewYearRowForm if is_new_year else RowForm)(request.POST, request.FILES)
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.add_row(
                work=work,
                year=year,
                new_year=data.get("new_year", ""),
                happened_on=data["happened_on"],
                text=data["text"],
                url=data["url"],
                uploads=data["files"],
                actor=request.user,
                once_token=_token(request),
            )
        except services.AlreadySaved as error:
            messages.info(request, str(error))
            return redirect(_here(work))
        except DomainError as error:
            form.add_error(None, str(error))
        else:
            return redirect(_here(work, **({"ava": str(year.pk)} if year else {})))
    return _render_page(request, work, adding=adding, form=form, status=400)


@login_required
@business_write_required
@require_http_methods(["POST"])
def row_edit(request: HttpRequest, pk: Any, row_id: Any) -> HttpResponse:
    work = _work(request, pk)
    row = _row(work, row_id)
    form = EditRowForm(request.POST, request.FILES, row=row)
    ticked = request.POST.getlist("kustuta_fail")[:200]
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.edit_row(
                row=row,
                year=data.get("year"),
                happened_on=data["happened_on"],
                text=data["text"],
                url=data["url"],
                uploads=data["files"],
                remove=_ticked_files(request, row, ticked),
                actor=request.user,
                once_token=_token(request),
            )
        except services.AlreadySaved as error:
            messages.info(request, str(error))
            return redirect(_here(work))
        except DomainError as error:
            form.add_error(None, str(error))
        else:
            year = data.get("year")
            return redirect(_here(work, **({"ava": str(year.pk)} if year else {})))
    return _render_page(request, work, row=row, form=form, removing=ticked, status=400)


def _ticked_files(request: HttpRequest, row: OtherWorkRow, ticked: list[str]) -> list[Document]:
    return [
        document
        for document in Document.objects.visible_to(request.user).filter(other_work_file__row=row)
        if str(document.pk) in ticked
    ]


@login_required
@business_write_required
@require_http_methods(["POST"])
def row_remove(request: HttpRequest, pk: Any, row_id: Any) -> HttpResponse:
    work = _work(request, pk)
    row = _row(work, row_id)
    try:
        services.remove_row(row=row, actor=request.user)
    except DomainError as error:
        return _render_page(request, work, error=str(error), status=400)
    return redirect(_here(work, **({"ava": str(row.year_id)} if row.year_id else {})))

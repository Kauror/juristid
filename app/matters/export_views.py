"""Teemad's two Excel downloads (app/matters/register_export.py).

Thin, and out of `app/matters/register_views.py` on purpose: the register view decides
nothing here. Both are reads, so both are GETs — an export changes no record —
behind the register's own gate (`@login_required`; the population starts from
`visible_to`, so an administrator without a business role gets an empty file,
exactly as they get an empty register). The response is private and never
cached (`app.core.xlsx_safety.workbook_response`; the whole-register file is
streamed from a temporary file with the same headers,
:func:`streamed_workbook_response`).

Each file served writes one ``EXPORT_GENERATED`` row — the export's name, the
row count and the filter names, never a title or the search text
(`app.audit.access.record_export`, B-01).
"""

from __future__ import annotations

import tempfile
import uuid
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, HttpRequest, HttpResponse, QueryDict
from django.http.response import HttpResponseBase
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from app.audit.access import record_export
from app.core.http import content_disposition
from app.core.xlsx_safety import XLSX_CONTENT_TYPE, workbook_response
from app.matters import register_export


def table_filters() -> frozenset[str]:
    """The parameter names «tabelis kuvatud infoga» honours, for its audit row.

    Exactly what the register reads (`register_views.REGISTER_PARAMS`: every filter, the
    status, the sort and the search) plus the chosen columns. The page number and
    the page size are not in it: the file is every page. Anything else on the
    address is counted on the row, never named (`app.audit.access`, B-01).
    """
    from app.matters.register_columns import COLUMNS_PARAM
    from app.matters.register_views import REGISTER_PARAMS

    return frozenset((*REGISTER_PARAMS, COLUMNS_PARAM))


def _conditions(params: Any, request: HttpRequest) -> list[str]:
    """The applied search, status and filters, in the words the page shows.

    The status is a segment on the page and not a chip, and it narrows even when
    the address names none: a bare register is «Avatud». The retired
    `?olek=arhiiv` has a chip of its own among the filters.
    """
    from app.matters.register_selection import selection_from
    from app.matters.register_views import STATUS_SEGMENTS, _active_filters

    words = []
    status = selection_from(request.user, params).status
    if status and status != "koik" and status in dict(STATUS_SEGMENTS):
        words.append(f"Olek: {dict(STATUS_SEGMENTS)[status]}")
    query = (params.get("q") or "").strip()
    if query:
        words.append(f"Otsing: {query}")
    words += [f"{chip['label']}: {chip['value']}" for chip in _active_filters(request, params)]
    return words


@login_required
@require_http_methods(["GET", "POST"])
def export_table(request: HttpRequest) -> HttpResponse:
    """«Laadi Excel tabelis kuvatud infoga» — the current address, every page of it.

    A POST is the register's selection bar (UI cleanup item 16): the address
    comes back in `paring`, and the ticked ids in `teemad` narrow the file to
    them — unless `koik` says the whole narrowing was chosen. Still a read: it
    changes nothing, and the POST only carries a list too long for a URL.
    """
    params: Any = request.GET
    only: list[str] | None = None
    if request.method == "POST":
        params = QueryDict(str(request.POST.get("paring", "")))
        if not request.POST.get("koik"):
            only = [value for value in request.POST.getlist("teemad") if _is_uuid(value)]
    workbook, rows = register_export.table_workbook(
        request.user, params, conditions=_conditions(params, request), only=only
    )
    response = workbook_response(workbook, register_export.table_filename(timezone.localdate()))
    record_export(
        request,
        export="matters.register_table",
        file_format="xlsx",
        rows=rows,
        params=params,
        honoured=table_filters(),
    )
    return response


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


def streamed_workbook_response(workbook: Any, filename: str) -> FileResponse:
    """`workbook_response`, served from a temporary file in blocks (PERF-11).

    The whole-register file is the one export that grows with the register, and
    `workbook_response` holds it in memory twice over (the buffer and its copy)
    for as long as the download takes. Here it is saved to an anonymous
    temporary file, which the response reads in blocks and closes — and so
    removes — when the download ends. The bytes and every header are the ones
    `workbook_response` sends: the same type, the same RFC 6266 disposition,
    ``Cache-Control: private, no-store`` and ``nosniff``.
    """
    spool = tempfile.TemporaryFile()  # FileResponse closes it, and closing removes it.
    try:
        workbook.save(spool)
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    response = FileResponse(spool, content_type=XLSX_CONTENT_TYPE)
    response["Content-Disposition"] = content_disposition("attachment", filename)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_GET
def export_full(request: HttpRequest) -> HttpResponseBase:
    """«Laadi Excel kõikide andmetega» — every visible Teema, every supported field."""
    workbook, rows = register_export.full_workbook(request.user)
    response = streamed_workbook_response(
        workbook, register_export.full_filename(timezone.localdate())
    )
    record_export(
        request, export="matters.register_full", file_format="xlsx", rows=rows, params=None
    )
    return response

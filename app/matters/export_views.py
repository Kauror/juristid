"""Teemad's two Excel downloads (app/matters/register_export.py).

Thin, and out of `app/matters/views.py` on purpose: the register view decides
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
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.utils import timezone
from django.views.decorators.http import require_GET

from app.audit.access import record_export
from app.core.http import content_disposition
from app.core.xlsx_safety import XLSX_CONTENT_TYPE, workbook_response
from app.matters import register_export


def table_filters() -> frozenset[str]:
    """The parameter names «tabelis kuvatud infoga» honours, for its audit row.

    Exactly what the register reads (`views.REGISTER_PARAMS`: every filter, the
    status, the sort and the search) plus the chosen columns. The page number and
    the page size are not in it: the file is every page. Anything else on the
    address is counted on the row, never named (`app.audit.access`, B-01).
    """
    from app.matters.register_columns import COLUMNS_PARAM
    from app.matters.views import REGISTER_PARAMS

    return frozenset((*REGISTER_PARAMS, COLUMNS_PARAM))


def _conditions(request: HttpRequest) -> list[str]:
    """The applied search and filters, in the chip words the page shows."""
    from app.matters.views import _active_filters

    words = []
    query = (request.GET.get("q") or "").strip()
    if query:
        words.append(f"Otsing: {query}")
    words += [f"{chip['label']}: {chip['value']}" for chip in _active_filters(request, request.GET)]
    return words


@login_required
@require_GET
def export_table(request: HttpRequest) -> HttpResponse:
    """«Laadi Excel tabelis kuvatud infoga» — the current address, every page of it."""
    workbook, rows = register_export.table_workbook(
        request.user, request.GET, conditions=_conditions(request)
    )
    response = workbook_response(workbook, register_export.table_filename(timezone.localdate()))
    record_export(
        request,
        export="matters.register_table",
        file_format="xlsx",
        rows=rows,
        params=request.GET,
        honoured=table_filters(),
    )
    return response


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

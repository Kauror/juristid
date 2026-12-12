"""Haldus → Süsteem ja õigused → Tarkvara versioonid (docs/adr/0256).

Read-only, for a verified technical administrator (`may_open_system`), like Süsteemi seis. The
page calls no outside service: it lays out the last hand-over and what this process runs.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.haldus.views import _context, _require
from app.software_updates import reading


@never_cache
@require_http_methods(["GET"])
def software(request: HttpRequest) -> HttpResponse:
    _require(request, "tarkvara")
    found = reading.overview()
    return render(
        request,
        "haldus/software.html",
        _context(request, "tarkvara", overview=found, status_labels=reading.STATUS_LABELS),
    )

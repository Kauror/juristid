"""Haldus → Süsteem ja õigused → Andmebaasi ühendused (security audit H-03, docs/adr/0257).

For a verified technical administrator (`may_open_system`), like Süsteemi seis. Read-only: the
sessions open now, from ``pg_stat_activity`` (never their queries), and the last week's
connections, disconnections and refused sign-ins from PostgreSQL's own log
(`app.haldus.db_connections`).
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.haldus import db_connections
from app.haldus.views import _context, _require

SECTION = "andmebaasi_uhendused"


@never_cache
@require_http_methods(["GET"])
def db_connections_page(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    return render(
        request,
        "haldus/db_connections.html",
        _context(
            request,
            SECTION,
            overview=db_connections.overview(),
            sessions=db_connections.current_sessions(),
            tail_mb=db_connections.TAIL_BYTES // (1024 * 1024),
            max_events=db_connections.MAX_EVENTS,
        ),
    )

"""Haldus → Süsteem ja õigused → Vead (docs/adr/0279).

For a verified technical administrator (`may_open_system`), read-only: what
`app.core.failures` recorded, one block per kind of failure with its days inside. The
Teema's number is shown and linked only to a reader who may open that Teema.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts.enums import UserRole
from app.ai_usage.models import Service
from app.core.models import FailureReason, RecordedFailure
from app.haldus import sections
from app.haldus.views import _context, _require
from app.register_watch.models import WatchSource

SECTION = "vead"
PERIODS = (
    ("7", "Viimased 7 päeva"),
    ("30", "Viimased 30 päeva"),
    ("90", "Viimased 90 päeva"),
)
#: Kinds on one page and days shown inside one kind; the counts are always whole.
KINDS_SHOWN = 100
ROWS_SHOWN = 50
NEW_FOR = dt.timedelta(hours=24)

#: The words on the buttons that ask an AI or another outside service. Any other press is
#: shown by its route name.
BUTTONS = {
    "haldus:ai_helpers_run": "Käivita kohe",
    "stats_chat:ask_post": "Küsi",
    "register_watch:decide": "Lisa märkena",
    "account_admin:send_link": "Saada kutse või link",
}
#: Services that are not the model's (those have their names in the AI ledger).
SERVICES = {
    "register": "Ministeeriumi register",
    "riigikogu": WatchSource.RIIGIKOGU.label,
    "email": "E-post",
}
TEEMA_PAGE = "Teema leht"
#: The other pages people work on, by their own names; the rest show the route name.
PAGES = {
    "matters:my_work": "Minu asjad",
    "matters:my_board": "Minu statistika",
    "matters:my_statistics": "Minu statistika",
    "matters:my_deadlines": "Minu tähtajad",
    "matters:department": "Osakond",
    "matters:matter_list": "Teemad",
    "matters:matter_create": "Uus teema",
    "stats_chat:ask": "Küsi",
    "register_watch:review": "Monitooring",
}


def page_label(route: str) -> str:
    from app.reporting.views import TABS

    if route in PAGES:
        return PAGES[route]
    if route.startswith("matters:matter_"):
        return TEEMA_PAGE
    for _, label, tab in TABS:
        if route == tab:
            return f"Statistika: {label}"
    item = sections.home_of(route)
    return item.label if item is not None else route


def press_label(route: str, method: str) -> str:
    if method in ("GET", "HEAD", ""):
        return "Lehe avamine"
    return BUTTONS.get(route, route)


def service_label(service: str) -> str:
    return SERVICES.get(service) or dict(Service.choices).get(service, service)


def _teemad(user: Any, rows: list[RecordedFailure]) -> dict[Any, Any]:
    from app.matters.models import Matter

    ids = {row.matter_id for row in rows if row.matter_id}
    if not ids:
        return {}
    return {m.pk: m for m in Matter.objects.visible_to(user).filter(pk__in=ids)}


def kinds(user: Any, rows: list[RecordedFailure], *, now: dt.datetime) -> list[dict[str, Any]]:
    """The rows (newest first) by kind, the most recently met kind first."""
    first = dict(_first_stored({row.kind for row in rows}))
    teemad = _teemad(user, rows)
    roles = dict(UserRole.choices)
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind = found.get(row.kind)
        if kind is None:
            kind = found[row.kind] = {
                "id": row.kind,
                "reason": FailureReason(row.reason).label,
                "page": page_label(row.page) or "—",
                "press": press_label(row.route, row.method),
                "service": service_label(row.service),
                "error": " ".join(part for part in (row.error_type, str(row.status or "")) if part),
                "place": f"{row.place}:{row.line}" if row.place else "",
                "last_at": row.last_at,
                "new": first[row.kind] > now - NEW_FOR,
                "count": 0,
                "rows": [],
            }
        kind["count"] += row.count
        if len(kind["rows"]) < ROWS_SHOWN:
            kind["rows"].append(
                {
                    "last_at": row.last_at,
                    "matter": teemad.get(row.matter_id),
                    "role": roles.get(row.role, row.role) or "Sisse logimata",
                    "release": row.release[:8],
                    "count": row.count,
                }
            )
    return list(found.values())


def _first_stored(names: set[str]) -> Any:
    from django.db.models import Min

    return (
        RecordedFailure.objects.filter(kind__in=names)
        .values_list("kind")
        .annotate(first=Min("stored_at"))
        .order_by()
    )


@never_cache
@require_http_methods(["GET"])
def failures_page(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    period = request.GET.get("periood", "30")
    if period not in dict(PERIODS):
        period = "30"
    now = timezone.now()
    since = timezone.localdate(now) - dt.timedelta(days=int(period) - 1)
    found = kinds(request.user, list(RecordedFailure.objects.filter(day__gte=since)), now=now)
    return render(
        request,
        "haldus/failures.html",
        _context(
            request,
            SECTION,
            periods=PERIODS,
            period=period,
            kinds=found[:KINDS_SHOWN],
        ),
    )

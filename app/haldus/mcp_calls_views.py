"""Haldus → Integratsioonid → MCP päringud (docs/adr/0252).

Read-only for a verified technical administrator (the same predicate as AI kasutus): which tools
the connected AI clients called, who called them, with which search words and filters, and which
calls found nothing or failed. Juristid never sees a person's question, only the tool calls the
model made of it, so this is a usage log, not a transcript. The retention
(`call_log.RETENTION_DAYS`) is the nightly cycle's ``maintenance`` step (audit A-05), so it holds
whether or not anybody opens the page. Until that step has left its first scheduled record the page
still purges on opening, as before: a release whose host script was not installed yet must not
stop the retention altogether (review of A-05). After the first record the page writes nothing.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Any

from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.db.models.functions import TruncDate
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.haldus.views import _context, _require
from app.mcp_writes import call_log
from app.mcp_writes.models import McpToolCall

PAGE_SIZE = 50
TOP = 15
PERIODS = (
    ("1", "Täna"),
    ("7", "Viimased 7 päeva"),
    ("30", "Viimased 30 päeva"),
    ("all", "Kogu hoitud aeg"),
)
#: The argument that holds the model's own words, per tool, in the order they are tried.
SEARCH_KEYS = ("query", "q", "text", "search", "title", "name", "entity", "metric")
OUTCOME_LABELS = {
    "ok": "Õnnestus",
    "not_found": "Ei leidnud",
    "invalid_argument": "Vigane argument",
    "reader_error": "Lugemisviga",
    "rate_limited": "Piir täis",
    "timeout": "Aegus",
    "unauthorized": "Luba puudub",
    "error": "Viga",
}


def _period(request: HttpRequest) -> str:
    key = request.GET.get("periood", "7")
    return key if key in {name for name, _ in PERIODS} else "7"


def _words(arguments: Any) -> str:
    """What the model searched for or asked about, as one short line."""
    if not isinstance(arguments, dict):
        return ""
    for key in SEARCH_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _filters(arguments: Any) -> str:
    """The other arguments, as «key=value» pairs, without the search words."""
    if not isinstance(arguments, dict):
        return ""
    parts = []
    for key, value in arguments.items():
        if isinstance(value, str) and key in SEARCH_KEYS:
            continue
        if value in (None, "", [], False):
            continue
        shown = ", ".join(str(item) for item in value) if isinstance(value, list) else str(value)
        parts.append(f"{key}={shown[:80]}")
    return "; ".join(parts)


def _empty(call: McpToolCall) -> bool:
    return call.outcome == "ok" and call.result_count == 0


def _maintenance_has_run() -> bool:
    """Whether the nightly ``maintenance`` step has left a scheduled record yet."""
    from app.core.models import NightlyStepRecord

    return NightlyStepRecord.objects.filter(step="maintenance", manual=False).exists()


@never_cache
@require_http_methods(["GET"])
def mcp_calls(request: HttpRequest) -> HttpResponse:
    _require(request, "mcp_paringud")
    if not _maintenance_has_run():
        call_log.purge_expired()
    key = _period(request)
    tool = request.GET.get("tool", "")[:64]
    only = request.GET.get("naita", "")
    calls = McpToolCall.objects.all()
    if key != "all":
        first = timezone.localdate() - dt.timedelta(days=int(key) - 1)
        calls = calls.filter(
            created_at__gte=timezone.make_aware(dt.datetime.combine(first, dt.time.min))
        )
    if tool:
        calls = calls.filter(tool=tool)
    if only == "tuhjad":
        calls = calls.filter(outcome="ok", result_count=0)
    elif only == "vead":
        calls = calls.exclude(outcome="ok")
    elif only == "probleemid":
        calls = calls.filter(~Q(outcome="ok") | Q(result_count=0))

    total = calls.count()
    problems = calls.filter(~Q(outcome="ok") | Q(result_count=0)).count()
    by_day = [
        (row["day"], row["n"], row["people"])
        for row in calls.annotate(
            day=TruncDate("created_at", tzinfo=timezone.get_current_timezone())
        )
        .values("day")
        .annotate(n=Count("pk"), people=Count("user", distinct=True))
        .order_by("-day")[:60]
    ]
    by_tool = list(
        calls.values("tool")
        .annotate(
            n=Count("pk"),
            empty=Count("pk", filter=Q(outcome="ok", result_count=0)),
            failed=Count("pk", filter=~Q(outcome="ok")),
            ms=Avg("duration_ms"),
        )
        .order_by("-n")
    )
    by_user = _by_user(calls)
    searches: Counter[str] = Counter()
    for (arguments,) in calls.filter(
        tool__in=("search_everything", "query_data", "get_metric")
    ).values_list("arguments")[:5000]:
        words = _words(arguments)
        if words:
            searches[words.casefold()] += 1
    page = Paginator(calls.select_related("user"), PAGE_SIZE).get_page(request.GET.get("leht"))
    rows = [
        {
            "call": call,
            "who": "Anonüümne"
            if call.anonymous
            else (call.user.get_full_name() if call.user else "—"),
            "words": _words(call.arguments),
            "filters": _filters(call.arguments),
            "empty": _empty(call),
            "label": OUTCOME_LABELS.get(call.outcome, call.outcome),
        }
        for call in page.object_list
    ]
    query = request.GET.copy()
    query.pop("leht", None)
    return render(
        request,
        "haldus/mcp_calls.html",
        _context(
            request,
            "mcp_paringud",
            periods=PERIODS,
            period=key,
            tool=tool,
            shown=only,
            tools=list(
                McpToolCall.objects.values_list("tool", flat=True).distinct().order_by("tool")
            ),
            total=total,
            problems=problems,
            by_day=by_day,
            by_tool=by_tool,
            by_user=by_user,
            top_searches=searches.most_common(TOP),
            empty_searches=_empty_searches(calls),
            page=page,
            rows=rows,
            query=query.urlencode(),
            retention=call_log.RETENTION_DAYS,
            oldest=McpToolCall.objects.order_by("created_at")
            .values_list("created_at", flat=True)
            .first(),
        ),
    )


ANONYMOUS_CALLER = "Anonüümne (ilma sisselogimiseta)"
UNKNOWN_CALLER = "Tundmatu või kustutatud kasutaja"


def _by_user(calls: Any) -> list[tuple[str, int]]:
    """Calls per caller, grouped by the user's id and never by the name shown (audit A-23).

    Two people may share a display name, and a renamed person is still one person, so the group
    is the account and the name is only its label. Where two shown rows would read the same, the
    sign-in name (UPN) tells them apart. Anonymous calls and calls whose account is gone (or was
    never known) are their own rows, never folded into a person or into each other.
    """
    rows = list(
        calls.values("user", "user__display_name", "user__upn", "anonymous")
        .annotate(n=Count("pk"))
        .order_by("-n", "user")[:30]
    )

    def name(row: dict[str, Any]) -> str:
        if row["anonymous"]:
            return ANONYMOUS_CALLER
        if row["user"] is None:
            return UNKNOWN_CALLER
        return row["user__display_name"] or row["user__upn"] or UNKNOWN_CALLER

    shown = Counter(name(row) for row in rows if row["user"] is not None and not row["anonymous"])
    out: list[tuple[str, int]] = []
    for row in rows:
        label = name(row)
        if (
            row["user"] is not None
            and not row["anonymous"]
            and shown[label] > 1
            and row["user__upn"]
        ):
            label = f"{label} ({row['user__upn']})"
        out.append((label, row["n"]))
    return out


def _empty_searches(calls: Any) -> list[tuple[str, str, int]]:
    """Searches that found nothing or failed, most often first (what ChatGPT could not answer)."""
    counts: Counter[tuple[str, str]] = Counter()
    for tool_name, outcome, arguments in calls.filter(
        ~Q(outcome="ok") | Q(result_count=0)
    ).values_list("tool", "outcome", "arguments")[:5000]:
        label = _words(arguments) or _filters(arguments) or "(ilma sõnadeta)"
        result = OUTCOME_LABELS.get(outcome, outcome) if outcome != "ok" else "tulemusi ei olnud"
        counts[(tool_name, f"{label[:120]} — {result}")] += 1
    return [(tool_name, text, n) for (tool_name, text), n in counts.most_common(TOP)]

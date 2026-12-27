"""Haldus → Rakendus → Tagasiside: every comment left on the pages, grouped by page type.

Open to anybody who may leave a comment, without the administrator sign-in (the
owner, 18.12.2026), and to a verified administrator. A business reader sees
every comment; anybody else their own (`app.feedback.access`). Filters: status
(all by default: handled comments stay as closed accordions), page family, author.
«Lae alla» gives the same rows as one JSON file with the screenshots beside it, in a zip
(docs/adr/0263).
"""

from __future__ import annotations

import io
import json
import zipfile

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.feedback import access, pages, services
from app.feedback.models import FeedbackStatus, PageComment
from app.haldus.views import NOT_HERE, _context, _require

SECTION = "tagasiside"
STATUS_FILTERS = (("open", "Avatud"), ("closed", "Lahendatud"), ("all", "Kõik"))
MAX_ROWS = 500


def _filtered(request: HttpRequest) -> tuple[list[PageComment], int, dict[str, str]]:
    """The newest `MAX_ROWS` comments of the filter, and how many it has in all."""
    queryset = services.visible(request.user, sees_all=access.sees_all(request))
    status = request.GET.get("olek", "all")
    if status not in {key for key, _ in STATUS_FILTERS}:
        status = "all"
    if status == "open":
        queryset = queryset.filter(status=FeedbackStatus.OPEN)
    elif status == "closed":
        queryset = queryset.exclude(status=FeedbackStatus.OPEN)
    family = request.GET.get("leht", "")
    if family:
        queryset = queryset.filter(page_family=family[:100])
    comments = list(queryset[:MAX_ROWS])
    total = queryset.count() if len(comments) == MAX_ROWS else len(comments)
    return comments, total, {"olek": status, "leht": family}


@never_cache
@require_http_methods(["GET"])
def feedback_page(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    comments, total, chosen = _filtered(request)
    with_pictures = set(
        PageComment.objects.filter(
            pk__in=[c.pk for c in comments], screenshot__isnull=False
        ).values_list("pk", flat=True)
    )
    for comment in comments:
        comment.picture = comment.pk in with_pictures  # type: ignore[attr-defined]
        comment.crop_style = services.crop_style(comment.client) if comment.picture else ""  # type: ignore[attr-defined]
        comment.may_set_status = access.may_set_status(request, comment)  # type: ignore[attr-defined]
        comment.may_change = access.may_change(request, comment)  # type: ignore[attr-defined]
        comment.family_label = pages.family_label(comment.page_family, comment.page_title)  # type: ignore[attr-defined]
        comment.matter_label = services.matter_label(comment)  # type: ignore[attr-defined]
        comment.author_name = services.person(comment.author)  # type: ignore[attr-defined]
        comment.resolver_name = services.person(comment.resolved_by)  # type: ignore[attr-defined]
    families = (
        services.visible(request.user, sees_all=access.sees_all(request))
        .values_list("page_family", "page_title")
        .order_by("page_family")
        .distinct("page_family")
    )
    return render(
        request,
        "haldus/feedback.html",
        _context(
            request,
            SECTION,
            groups=services.grouped(comments),
            total=total,
            shown=len(comments),
            chosen=chosen,
            status_filters=STATUS_FILTERS,
            families=[(key, pages.family_label(key, title)) for key, title in families],
            statuses=FeedbackStatus.choices,
        ),
    )


@never_cache
@require_http_methods(["GET"])
def feedback_export(request: HttpRequest) -> HttpResponse:
    if not access.may_open_list(request):
        raise Http404(NOT_HERE)
    _require(request, SECTION)
    comments, total, _ = _filtered(request)
    buffer = io.BytesIO()
    rows = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for comment in comments:
            row = services.as_dict(comment)
            picture = (
                PageComment.objects.filter(pk=comment.pk)
                .values_list("screenshot", flat=True)
                .first()
            )
            if picture:
                name = f"{comment.code}.png"
                archive.writestr(name, bytes(picture))
                row["screenshot_file"] = name
            rows.append(row)
        archive.writestr(
            "tagasiside.json",
            json.dumps(
                {"exported_at": timezone.now().isoformat(), "total": total, "comments": rows},
                ensure_ascii=False,
                indent=2,
            ),
        )
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    response = HttpResponse(buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="tagasiside-{stamp}.zip"'
    return response

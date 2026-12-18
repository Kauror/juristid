"""The page script's endpoints, mounted at ``/tagasiside/`` (docs/adr/0263).

JSON in and out for the script on every page: save a comment, list the open
ones on this address, change one's status, edit or delete one's own. The
screenshot is served as a PNG to whoever may see the comment. Every route asks
`app.feedback.access` again, and an unknown and an invisible comment are the
same 404.
"""

from __future__ import annotations

import json
from typing import Any

from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.core.request_params import safe_local_path
from app.feedback import access, services
from app.feedback.models import PageComment

#: The JSON body of a save may carry a screenshot of up to about 1.5 MB as base64.
MAX_BODY_BYTES = 2_500_000


def _refuse(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def _visible_comment(request: HttpRequest, pk: Any) -> PageComment:
    queryset = services.visible(request.user, sees_all=access.sees_all(request))
    comment = queryset.filter(pk=pk).first()
    if comment is None:
        raise Http404("Ei leitud.")
    return comment


def _payload(request: HttpRequest, comment: PageComment) -> dict[str, Any]:
    data = services.as_dict(comment)
    data["has_screenshot"] = PageComment.objects.filter(
        pk=comment.pk, screenshot__isnull=False
    ).exists()
    data["screenshot_url"] = (
        reverse("feedback:screenshot", args=[comment.pk]) if data["has_screenshot"] else None
    )
    data["may_change"] = access.may_change(request, comment)
    data["may_set_status"] = access.may_set_status(request, comment)
    return data


@never_cache
@require_http_methods(["POST"])
def create(request: HttpRequest) -> HttpResponse:
    if not access.may_comment(request):
        return _refuse("Tagasiside jätmiseks vali enda nimi.", 403)
    if request.content_type != "application/json":
        # The script sends JSON only; a form post has already been parsed by
        # the time the view runs, so its body is no longer there to read.
        return _refuse("Vigane päring.", 415)
    if len(request.body) > MAX_BODY_BYTES:
        return _refuse("Kommentaar on liiga suur.", 413)
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return _refuse("Vigane päring.")
    if not isinstance(data, dict):
        return _refuse("Vigane päring.")
    try:
        comment = services.create(request.user, data)
    except services.Refused as refusal:
        return _refuse(str(refusal))
    return JsonResponse({"comment": _payload(request, comment)}, status=201)


@never_cache
@require_http_methods(["GET"])
def on_page(request: HttpRequest) -> HttpResponse:
    """The open comments on this address that this reader may see."""
    if not access.may_comment(request) and not access.sees_all(request):
        # Nobody signed in, or the shared gate without a persona: the route is
        # not there for them, as for every business route.
        raise Http404("Ei leitud.")
    queryset = services.visible(request.user, sees_all=access.sees_all(request))
    rows = services.on_page(queryset, request.GET.get("path", ""))[:200]
    with_pictures = set(
        PageComment.objects.filter(
            pk__in=[c.pk for c in rows], screenshot__isnull=False
        ).values_list("pk", flat=True)
    )
    comments = []
    for comment in rows:
        data = services.as_dict(comment)
        data["has_screenshot"] = comment.pk in with_pictures
        data["screenshot_url"] = (
            reverse("feedback:screenshot", args=[comment.pk])
            if comment.pk in with_pictures
            else None
        )
        data["may_change"] = access.may_change(request, comment)
        data["may_set_status"] = access.may_set_status(request, comment)
        comments.append(data)
    return JsonResponse({"comments": comments})


@never_cache
@require_http_methods(["GET"])
def screenshot(request: HttpRequest, pk: Any) -> HttpResponse:
    comment = _visible_comment(request, pk)
    picture = PageComment.objects.filter(pk=comment.pk).values_list("screenshot", flat=True).first()
    if not picture:
        raise Http404("Pilti ei ole.")
    response = HttpResponse(bytes(picture), content_type="image/png")
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = f'inline; filename="{comment.code}.png"'
    return response


def _back(request: HttpRequest) -> str:
    return safe_local_path(request.POST.get("next"), host=request.get_host()) or reverse(
        "haldus:feedback"
    )


def _wants_json(request: HttpRequest) -> bool:
    return "application/json" in request.headers.get("Accept", "")


@never_cache
@require_http_methods(["POST"])
def set_status(request: HttpRequest, pk: Any) -> HttpResponse:
    comment = _visible_comment(request, pk)
    if not access.may_set_status(request, comment):
        raise Http404("Ei leitud.")
    try:
        services.set_status(
            comment, request.user, request.POST.get("status", ""), request.POST.get("note", "")
        )
    except services.Refused as refusal:
        return _refuse(str(refusal))
    if _wants_json(request):
        return JsonResponse({"comment": _payload(request, comment)})
    return HttpResponseRedirect(_back(request))


@never_cache
@require_http_methods(["POST"])
def edit(request: HttpRequest, pk: Any) -> HttpResponse:
    comment = _visible_comment(request, pk)
    if not access.may_change(request, comment):
        raise Http404("Ei leitud.")
    try:
        services.edit_body(comment, request.POST.get("body", ""))
    except services.Refused as refusal:
        return _refuse(str(refusal))
    if _wants_json(request):
        return JsonResponse({"comment": _payload(request, comment)})
    return HttpResponseRedirect(_back(request))


@never_cache
@require_http_methods(["POST"])
def delete(request: HttpRequest, pk: Any) -> HttpResponse:
    comment = _visible_comment(request, pk)
    if not access.may_change(request, comment):
        raise Http404("Ei leitud.")
    get_object_or_404(PageComment, pk=comment.pk).delete()
    if _wants_json(request):
        return JsonResponse({"deleted": str(pk)})
    return HttpResponseRedirect(_back(request))

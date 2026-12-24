"""What every open page asks once a minute: does the site close soon? (docs/adr/0275)."""

from __future__ import annotations

from django.http import HttpRequest, JsonResponse
from django.utils.formats import date_format
from django.utils.timezone import localtime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app.version_update import requests


@never_cache
@require_safe
def closing(request: HttpRequest) -> JsonResponse:
    at = requests.closes_at()
    line = ""
    if at is not None:
        line = (
            f"Eelnõude töölaud sulgub uuendamiseks kell {date_format(localtime(at), 'G.i')}. "
            "Salvesta oma töö."
        )
    return JsonResponse({"line": line})

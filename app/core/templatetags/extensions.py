"""The add-on entries the core pages draw (`app.core.extensions`)."""

from __future__ import annotations

from typing import Any

from django import template
from django.urls import reverse

from app.core import extensions

register = template.Library()


@register.simple_tag(takes_context=True)
def statistika_extra_tabs(context: Any) -> list[dict[str, Any]]:
    """Each registered Statistika tab this person sees, marked active on its own pages."""
    request = context.get("request")
    if request is None:
        return []
    match = getattr(request, "resolver_match", None)
    namespace = getattr(match, "namespace", "") if match is not None else ""
    out = []
    for tab in extensions.statistika_tabs(request):
        out.append(
            {
                "key": tab.key,
                "label": tab.label,
                "url": reverse(tab.url_name),
                "active": bool(namespace) and tab.url_name.split(":")[0] == namespace,
            }
        )
    return out

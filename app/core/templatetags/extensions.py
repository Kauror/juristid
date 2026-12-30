"""The add-on entries the core pages draw (`app.core.extensions`)."""

from __future__ import annotations

from typing import Any

from django import template

from app.core import extensions

register = template.Library()


@register.simple_tag(takes_context=True)
def extra_menu_links(context: Any) -> list[extensions.MenuLink]:
    """The add-ons' top-menu links this request's person sees."""
    request = context.get("request")
    return extensions.menu_links(request) if request is not None else []

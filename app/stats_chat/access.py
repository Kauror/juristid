"""Whether the module is on, and whether this person may ask (docs/adr/0260 §2)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import Http404

#: The existing Claude key (owner 15.12), read when a question is asked (ADR 0260 §4).
from app.core.model_key import KEY_NAME, key_from_text, model_key
from app.stats_chat.enums import Audience

__all__ = [
    "KEY_NAME",
    "NOT_HERE",
    "current_settings",
    "enabled",
    "key_from_text",
    "may_ask",
    "model_key",
    "require_ask",
]

NOT_HERE = "Lehte ei leitud."


def enabled() -> bool:
    """``JURISTID_STATS_CHAT``: off, every route is a 404 and nothing reaches the model."""
    return bool(getattr(settings, "STATS_CHAT_ENABLED", False))


def current_settings() -> Any:
    """The settings row; an unsaved one that lets nobody ask when the row is missing."""
    from app.stats_chat.models import ChatSettings

    found = ChatSettings.objects.order_by("created_at").first()
    return found if found is not None else ChatSettings(audience=Audience.NOBODY)


def may_ask(user: Any, chat_settings: Any = None) -> bool:
    """On, signed in, and inside the audience the administrator chose."""
    if not enabled() or not getattr(user, "is_authenticated", False):
        return False
    if not getattr(user, "pk", None):
        return False
    found = chat_settings if chat_settings is not None else current_settings()
    audience = found.audience
    if audience == Audience.EVERYONE:
        return True
    if audience == Audience.NOBODY or found.pk is None:
        return False
    listed = found.people.filter(pk=user.pk).exists()
    if audience == Audience.LISTED:
        return listed
    if audience == Audience.HEAD:
        from app.core.authorization import is_department_head

        return listed or is_department_head(user)
    return False


def require_ask(user: Any) -> None:
    """404 for anybody who may not ask: the box does not exist for them."""
    if not may_ask(user):
        raise Http404(NOT_HERE)

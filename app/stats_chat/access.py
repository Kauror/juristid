"""Whether the module is on, and whether this person may ask (docs/adr/0260 §2)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import Http404

from app.stats_chat.enums import Audience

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


def model_key() -> str:
    """The key for the model: the module's own, else the process's; "" when neither is set.

    The web container has no model key of its own (ADR 0255 amendment); the deployment adds
    ``JURISTID_STATS_CHAT_API_KEY``, a key used by this module only, so it can be limited and
    revoked on its own (ADR 0260 §4).
    """
    import os

    return str(getattr(settings, "STATS_CHAT_API_KEY", "") or "") or os.environ.get(
        "ANTHROPIC_API_KEY", ""
    )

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


KEY_NAME = "ANTHROPIC_API_KEY"


def key_from_text(text: str) -> str:
    """The key in a key file: its ``ANTHROPIC_API_KEY=`` line, else the file's one bare line.

    Nothing else in a KEY=VALUE file is read or kept, so a file that also holds other
    settings gives this module the key and only the key.
    """
    bare: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if sep:
            if name.strip().removeprefix("export ").strip() == KEY_NAME:
                return value.strip().strip('"').strip("'")
            continue
        bare.append(line)
    return bare[0] if len(bare) == 1 else ""


def model_key() -> str:
    """The existing Claude key (owner 15.12), read when a question is asked; "" when absent.

    The web container has no model key in its environment (ADR 0255 amendment); the
    deployment gives it a file, ``JURISTID_STATS_CHAT_KEY_FILE`` (ADR 0260 §4). Read on each
    question, so a key changed in that file is used without a restart.
    """
    import os
    from pathlib import Path

    path = str(getattr(settings, "STATS_CHAT_KEY_FILE", "") or "")
    if not path:
        return os.environ.get(KEY_NAME, "")
    try:
        return key_from_text(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""

"""The mark a browser keeps after it has opened the shared gate (docs/adr/0016).

One office is one network, so one person's wrong passwords used to make everybody there wait.
A browser that has opened the gate once carries a mark and is counted by itself
(`shared_gate.attempt`).

**The mark opens nothing.** It is a random number, signed by the server, that says «this
browser has given the right password»: no name, no address, no session. It only chooses the
counter a wrong password is counted on. A copy of it used elsewhere shares that one counter,
because the counter follows the mark, and all marked browsers on one network have an upper
limit together.

It holds for the password it was earned with (`shared_gate.credential_version`), so whoever
has a valid one of their own already knows the password; after a rotation every mark is void.
"""

from __future__ import annotations

import secrets

from django.conf import settings
from django.core import signing
from django.http import HttpRequest, HttpResponse
from django.utils.crypto import constant_time_compare

#: Renewed at every right password.
MAX_AGE_SECONDS = 90 * 24 * 60 * 60

_SALT = "app.accounts.known_browser"


def cookie_name() -> str:
    # `__Host-` for the reason the session's own cookie has it (config/settings.py).
    return "__Host-juristid-browser" if settings.SESSION_COOKIE_SECURE else "juristid-browser"


def mark_of(request: HttpRequest) -> str:
    """This browser's number, or "" when it has no mark that holds today."""
    from app.accounts.shared_gate import credential_version

    try:
        kept = signing.loads(
            request.COOKIES.get(cookie_name(), ""), salt=_SALT, max_age=MAX_AGE_SECONDS
        )
        number, version = kept
    except (signing.BadSignature, TypeError, ValueError):
        return ""
    current = credential_version()
    if not current or not constant_time_compare(str(version), current):
        return ""
    return str(number)


def remember(request: HttpRequest, response: HttpResponse) -> None:
    """Give the browser that has just opened the gate its mark, or renew the one it has."""
    from app.accounts.shared_gate import credential_version

    number = mark_of(request) or secrets.token_urlsafe(16)
    response.set_cookie(
        cookie_name(),
        signing.dumps([number, credential_version()], salt=_SALT),
        max_age=MAX_AGE_SECONDS,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )

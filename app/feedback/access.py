"""Who may leave, see and close page comments (docs/adr/0263, the owner's decisions of 18.12.2026).

* **Leave a comment:** anybody signed in as a person — a persona chosen behind
  the shared gate or a signed-in account, under any role. Never the shared
  gate's sentinel, which is not somebody.
* **See comments:** every reader of business content sees all of them, on the
  pages and in Haldus → Tagasiside, because a comment or its screenshot may
  quote a Teema. Somebody without business access (a technical administrator
  persona) sees their own, and all of them through a verified administrator
  session.
* **Change the status:** the author of the comment, the department head, or a
  verified administrator. **Edit or delete:** the author while it is open, or a
  verified administrator.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest

from app.accounts.enums import UserRole
from app.core.authorization import acting_role, may_read_business_content


def _user(request: HttpRequest) -> Any:
    return getattr(request, "user", None)


def is_person(user: Any) -> bool:
    return bool(acting_role(user))


def may_comment(request: HttpRequest) -> bool:
    return is_person(_user(request))


def _verified_administrator(request: HttpRequest) -> Any:
    from app.accounts import admin_session

    return admin_session.verified_administrator(request)


def sees_all(request: HttpRequest) -> bool:
    """All comments, not only one's own."""
    if may_read_business_content(_user(request)):
        return True
    return _verified_administrator(request) is not None


def user_sees_all(user: Any) -> bool:
    """The same question for a caller with no request (the MCP tools)."""
    return bool(may_read_business_content(user))


def may_open_list(request: HttpRequest) -> bool:
    """Haldus → Tagasiside: anybody who may comment, or a verified administrator."""
    return may_comment(request) or _verified_administrator(request) is not None


def may_set_status(request: HttpRequest, comment: Any) -> bool:
    user = _user(request)
    if _verified_administrator(request) is not None:
        return True
    if not is_person(user):
        return False
    if acting_role(user) == UserRole.DEPARTMENT_HEAD:
        return True
    return bool(comment.author_id == getattr(user, "pk", None))


def may_change(request: HttpRequest, comment: Any) -> bool:
    """Edit the text or delete: the author while open, or a verified administrator."""
    from app.feedback.models import FeedbackStatus

    if _verified_administrator(request) is not None:
        return True
    user = _user(request)
    return (
        is_person(user)
        and comment.author_id == getattr(user, "pk", None)
        and comment.status == FeedbackStatus.OPEN
    )

"""Who may use the department-level reads over MCP (docs/adr/0251).

By default the page's own rules: the head of department sees the Osakond sections and the
department-wide activity, and everyone sees the Monitooring candidates once the head opened the
page. For the testing phase one switch, ``MCP_OPEN_READ``, opens exactly those reads to every
connected reader. It changes nothing else: a caller still has to be a reader of business content
(``_require_reader`` runs first in every reader), the Teema visibility rule is the same, and the
write tools never look at this setting.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings


def open_read() -> bool:
    """True while every connection may use the department-level reads."""
    return bool(getattr(settings, "MCP_OPEN_READ", False))


def may_read_department(user: Any) -> bool:
    """Osakond's manager sections and the department-wide activity feed."""
    from app.core.authorization import may_view_department_management

    return open_read() or bool(may_view_department_management(user))


def may_read_candidates(user: Any) -> bool:
    """Monitooring: the draft candidates and the Riigikogu invitations."""
    from app.core.authorization import may_read_business_content
    from app.register_watch import candidate_notices

    if candidate_notices.may_see(user):
        return True
    return (
        open_read()
        and bool(getattr(user, "is_authenticated", False))
        and bool(may_read_business_content(user))
    )

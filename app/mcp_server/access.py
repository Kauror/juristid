"""Who may use the department-level reads over MCP (docs/adr/0251).

By default the page's own rules: the head of department sees the Osakond sections and the
department-wide activity, and everyone sees the Monitooring candidates once the head opened the
page. For the testing phase one switch, ``MCP_OPEN_READ``, opens exactly those reads to every
connected reader. It changes nothing else: a caller still has to be a reader of business content
(``_require_reader`` runs first in every reader), the Teema visibility rule is the same, and the
write tools never look at this setting.

What ChatGPT is never answered with (docs/adr/0282) is mostly the scope's business
(`app.core.authorization.without_restricted`). The records here have no visibility of their own,
so a scope does not reach them: a draft candidate, a Riigikogu invitation and a comment left on a
page are left out when the Teema they belong to, or point at, is «Piiratud». Asked from the
application itself («Küsi», the statistics board) nothing is left out.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db.models import Exists, OuterRef, Q, QuerySet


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


def _teema_is_open_to_chatgpt(path: str) -> Q:
    """Rows whose Teema at ``path`` is NORMAL, or that name none; anything else is out."""
    from app.core.enums import Visibility

    return Q(**{f"{path}__isnull": True}) | Q(**{f"{path}__visibility": Visibility.NORMAL})


def candidates(queryset: QuerySet[Any] | None = None) -> QuerySet[Any]:
    """The draft candidates a read may use, before anything is filtered or counted.

    A candidate that became, was linked to, or seems tied to a «Piiratud» Teema is left out whole:
    its title is as a rule the Teema's, and the model's reason may name it.
    """
    from app.core.authorization import restricted_is_left_out
    from app.register_watch.models import TopicCandidate

    rows = TopicCandidate.objects.all() if queryset is None else queryset
    if not restricted_is_left_out():
        return rows
    return rows.filter(
        _teema_is_open_to_chatgpt("matter"), _teema_is_open_to_chatgpt("related_matter")
    )


def invitations() -> QuerySet[Any]:
    """The Riigikogu invitations a read may use: none tied to a «Piiratud» record."""
    from app.core.authorization import UNRESTRICTED_OVERRIDE_VALUES, restricted_is_left_out
    from app.riigikogu.models import Invitation

    rows = Invitation.objects.all()
    if not restricted_is_left_out():
        return rows
    return rows.filter(
        Q(important_date__isnull=True)
        | Q(important_date__visibility_override__in=UNRESTRICTED_OVERRIDE_VALUES),
        _teema_is_open_to_chatgpt("important_date__matter"),
        _teema_is_open_to_chatgpt("candidate__matter"),
        _teema_is_open_to_chatgpt("candidate__related_matter"),
    )


def comments(queryset: QuerySet[Any]) -> QuerySet[Any]:
    """The page comments a read may use.

    A comment keeps the words somebody selected on the page, so one left on a «Piiratud» Teema is
    left out, and so is one left on a Teema that holds a «Piiratud» record: which record the words
    came from is not stored.
    """
    from app.core.authorization import restricted_is_left_out
    from app.mcp_server.sensitivity import child_families, restricted_children

    if not restricted_is_left_out():
        return queryset
    rows = queryset.filter(_teema_is_open_to_chatgpt("matter"))
    for model in child_families():
        rows = rows.exclude(Exists(restricted_children(model).filter(matter=OuterRef("matter"))))
    return rows

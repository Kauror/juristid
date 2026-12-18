"""`{% may_leave_feedback as ok %}`: whether this page draws «Anna tagasisidet» (docs/adr/0263)."""

from __future__ import annotations

from typing import Any

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def may_leave_feedback(context: Any) -> bool:
    request = context.get("request")
    if request is None:
        return False
    from app.feedback.access import may_comment

    return may_comment(request)

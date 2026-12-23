"""The two forms of a Minu asjad row's `⋯` menu, fetched when the menu first opens.

PERF-04 / UX-16 (audit r99): every row used to carry its «Nihuta kuupäeva» and
«Lisa meeldetuletus» forms inline, opened or not, and the calendar every
eligible step's date-shift form — about half of a 645 KB page for a desk of
eighty rows. The row now carries the two folds' summaries and an empty slot;
the slot asks here for its form the first time the menu opens
(templates/matters/partials/work_item_row.html). What arrives is the same
markup the page used to inline, so nothing looks or behaves differently once it
is there.

Out of `app/matters/views.py` for the reason `preview_views` is: two small
fragments with their own, deliberately small context.

**The same doors as the forms they draw.** A fragment is offered here exactly
when the page would have drawn it, and refused with a 404 otherwise — the
answer `get_visible_matter` gives, so a refusal never tells an outsider which
Teema or step exists:

* «Nihuta kuupäeva»: a writer of business content (`business_write_required`,
  the decorator on `shift_action_date_view`), a Teema they may see, a step on
  it they may see that is still current or planned and that the row model calls
  shiftable (`WorkItem.is_date_shiftable`, the template's own condition). The
  save is still `shift_action_date_view`, which asks all of it again under the
  Matter's lock.
* «Lisa meeldetuletus»: a signed-in reader and a Teema they may see — the
  check `notifications.views.personal_create` makes before it stores one.

Neither fragment writes anything. Both are one person's reading, so neither is
stored by a shared cache.
"""

from __future__ import annotations

import re
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from app.core.decorators import business_write_required, require_http_methods_once_found
from app.matters.models import Matter
from app.matters.work_items import WorkItem, action_item
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction

#: A row's own key, `<source>-<id>` (`data-row-key` on the row). It only names
#: the form's input ids so two rows' labels never point at each other's boxes;
#: nothing is looked up by it.
ROW_KEY = re.compile(r"^[A-Z_]{1,40}-[0-9a-f-]{1,40}$")


def _return_path(request: HttpRequest) -> str:
    """The page the menu was opened on, as the form's `tagasi` carries it.

    Only a local path is echoed; the save follows it only to Minu asjad or a
    colleague's desk anyway (`action_views._shift_return_url`), and anything else
    lands on Minu asjad there.
    """
    raw = request.GET.get("tagasi", "")
    if raw.startswith("/") and not raw.startswith("//") and "\\" not in raw:
        return raw
    return ""


def _private(response: HttpResponse) -> HttpResponse:
    response["Cache-Control"] = "private, no-store"
    return response


def _shiftable_item(request: HttpRequest, pk: Any, action_id: Any) -> WorkItem:
    """The step the «Nihuta kuupäeva» form is for, or a 404.

    A Teema they may see, a step of *that* Teema they may see that is still
    current or planned, and one the row model calls shiftable.
    """
    matter = Matter.objects.visible_to(request.user).filter(pk=pk).first()
    if matter is None:
        raise Http404("Teemat ei leitud.")
    action = (
        NextAction.objects.visible_to(request.user)
        .select_related("matter", "matter__owner", "matter__stage", "responsible")
        .filter(
            matter=matter,
            pk=action_id,
            status__in=(ActionStatus.OPEN, ActionStatus.PLANNED),
        )
        .first()
    )
    if action is None:
        raise Http404("Tegevust ei leitud.")
    item = action_item(action, timezone.localdate())
    if not item.is_date_shiftable:
        raise Http404("Tegevust ei leitud.")
    return item


@login_required
@business_write_required
@require_http_methods_once_found(["GET", "HEAD"], _shiftable_item)
def shift_form(request: HttpRequest, item: WorkItem) -> HttpResponse:
    """The «Nihuta kuupäeva» form for one step, as the row or calendar drew it.

    The Teema and the step are resolved **before** the method is refused
    (`require_http_methods_once_found`), so a step of another Teema is the same
    quiet 404 on every verb — never a 405 that would say the pair exists (the
    cross-Matter rule, tests/test_secres_b_cross_matter_ids.py). A right pair
    answers anything but GET or HEAD with 405, as `require_safe` would, and the
    route walk (tests/test_decorator_order.py) reads that declaration.
    """
    return _private(
        render(
            request,
            "matters/partials/date_shift_form.html",
            {"item": item, "return_path": _return_path(request)},
        )
    )


@login_required
@require_safe
def remind_form(request: HttpRequest, pk: Any) -> HttpResponse:
    """The «Lisa meeldetuletus» form for one Teema on the reader's own list."""
    matter = Matter.objects.visible_to(request.user).filter(pk=pk).first()
    if matter is None:
        raise Http404("Teemat ei leitud.")
    key = request.GET.get("rida", "")
    if not ROW_KEY.match(key):
        # Only the ids depend on it; a missing or malformed key names the form
        # after its Teema instead, and the save is the same.
        key = f"teema-{matter.pk}"
    return _private(
        render(
            request,
            "matters/partials/row_remind_form.html",
            {"matter": matter, "row_key": key},
        )
    )

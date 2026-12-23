"""Helpers every page of the work surfaces shares: page sizes, the private
note's form prefix, :func:`get_visible_matter` and the answer to a create form
submitted twice.

Out of `app/matters/views.py` so that the page view modules beside it can share
them. A page view module imports these from here, never from `views.py`;
`views.py` re-imports them, so `app.matters.views.<name>` keeps working.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect

from app.core.request_params import safe_local_path
from app.matters.models import Matter

PAGE_SIZE_PARAM = "kaupa"
PAGE_SIZE_CHOICES: tuple[int, ...] = (12, 30, 50)
PAGE_SIZE_ALL = "koik"
TIMELINE_PAGE_SIZE = 30


#: The private note's form prefix. It shares a field name with the composer —
#: both are called `body` — and two elements with the same id on one page make
#: every label ambiguous for a screen reader and for a browser test.
NOTE_PREFIX = "markmed"


def get_visible_matter(request: HttpRequest, pk: Any) -> Matter:
    """Fetch a Matter the signed-in user is allowed to read, or 404.

    404 rather than 403 on purpose: distinguishing "forbidden" from "missing"
    tells an unauthorized caller that a restricted Matter with that id exists.
    """
    queryset = (
        Matter.objects.visible_to(request.user)
        .select_related(
            "owner",
            "stage",
            "addressee_organisation",
            # The derived register row. Joined rather than reached for, because
            # the page asks it two separate questions — what the register's own
            # JÄRGMISEKS says, and what it observed around the outreach — and a
            # reverse one-to-one costs a query at the first access even when the
            # answer is that there is no row at all.
            "current_register_state",
        )
        .prefetch_related(
            "source_organisations",
            "policy_areas",
            "tags",
            "collaborators",
        )
    )
    return get_object_or_404(queryset, pk=pk)


#: What a repeated submission of an already saved `Uus teema` form is told.
CREATE_FORM_ALREADY_SUBMITTED = "See vorm on juba salvestatud — teist teemat ei loodud."


def _answer_repeated_create(request: HttpRequest, session: Any) -> HttpResponse:
    """The Teema the first submission created, not a second one.

    Where the first submission's Teema is still readable to this person, the
    answer is the page the first submission would have landed on, with a
    sentence saying why; otherwise the register. Never an error page — a
    retried request is an ordinary event, and what the person wanted exists.
    """
    messages.info(request, CREATE_FORM_ALREADY_SUBMITTED)
    matter_id = getattr(session, "matter_id", None)
    if (
        matter_id is not None
        and Matter.objects.visible_to(request.user).filter(pk=matter_id).exists()
    ):
        return redirect("matters:matter_detail", pk=matter_id)
    return redirect("matters:matter_list")


def _safe_next(request: HttpRequest) -> str:
    """A redirect target, only if it points back at this site.

    The same guard `app.accounts.views` applies to the persona switch: a `next`
    a browser sent is somebody's input until it has been checked.
    """
    # A path on this site and nothing else: `/teemad/`, never a host (even
    # this one), `//elsewhere`, `teemad/` or a bare URL name, which
    # `redirect()` would resolve as a view (ENG-046). Callers hand the answer to
    # `HttpResponseRedirect`, never to `redirect()`.
    return safe_local_path(
        request.POST.get("next"), host=request.get_host(), require_https=request.is_secure()
    )

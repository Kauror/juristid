"""View decorators for the HTTP authorization boundary.

Every view that reads business content is `@login_required`: a session that
is behind the shared gate but has chosen no persona is not an authorized
internal user, and `LOGIN_URL` sends it to the persona chooser
(docs/adr/0181). There used to be an exception, `@gate_required`, which let
Osakond, Statistika, Arvamused and the document routes render for such a
session as a department scope of NORMAL records. One internal read policy
retired it: the shared password proves somebody is behind the door, never that
an authorized person is reading. `tests/test_business_routes_need_a_reader.py`
walks every route so that no reading surface can reappear without one.

`viewer_for` stays, and after `login_required` it is simply the persona.

`@business_write_required` is the other half: the one place a mutating route
says "and this person may author business content". It holds no rule of its own
— the rule lives in `app.core.authorization.may_write_business_content` and
stays there — it is the HTTP boundary that applies it.

`require_http_methods_once_found` is `require_http_methods` for the one kind of
view that must not answer 405 first: a route whose ids name a pair (a step *of*
a Teema), where a 405 for a foreign pair would confirm that it exists.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from django.http import Http404, HttpRequest, HttpResponseNotAllowed
from django.http.response import HttpResponseBase

from app.accounts import shared_gate
from app.core.authorization import may_write_business_content


def viewer_for(request: HttpRequest) -> Any:
    """Who to authorize this request as: the persona.

    Behind `login_required` that is always `request.user`. Without a persona
    `shared_gate.viewer` answers the `DepartmentViewer` sentinel, which reads
    nothing since docs/adr/0181 — so a view that forgot its decorator would
    render empty rather than render the department.
    """
    return shared_gate.viewer(request)


#: What a refused business write says. Deliberately one sentence for every
#: route: the text a reader sees must not vary by endpoint, or the differences
#: become a map of what the application can do.
WRITE_REFUSED = "Selle toimingu jaoks on vaja sisu muutmise õigust."


def business_write_required[R: HttpResponseBase](
    view: Callable[..., R],
) -> Callable[..., R | HttpResponseBase]:
    """Refuse a request from somebody who may not author business content.

    **404, not 403**, matching the nine refusals already written by hand in
    `app.matters.views` and for the reason stated there: a reader who may not
    write is not told which surfaces exist for those who may. A 403 answers "you
    could do this with another role", which is a description of the application
    handed to exactly the person who should not have it.

    **Before anything else the view does.** Not after the object is fetched, not
    after the upload is parsed, not after the form validates — an unauthorized
    caller must not be able to spend the server's time, and must never reach a
    partially-applied write. This is why it is a decorator rather than a line
    inside each view body (§33).

    **It answers one question.** Whether this *actor* may write at all. Whether
    they may see the object is still `visible_to`, and whether a target may
    receive work is still `app.accounts.selectors`; both still run, and neither
    is replaced by this (§4, §14).

    Compose it *inside* `@login_required` so an anonymous request is still sent
    to sign in rather than told the route does not exist, and *outside*
    `@require_http_methods` so a non-writer gets the same 404 whatever verb they
    try — otherwise a 405 confirms the endpoint for the one caller who should
    learn nothing from it.
    """

    @functools.wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> R | HttpResponseBase:
        if not may_write_business_content(getattr(request, "user", None)):
            raise Http404(WRITE_REFUSED)
        return view(request, *args, **kwargs)

    return wrapper


def require_http_methods_once_found(
    request_method_list: list[str], lookup: Callable[..., Any]
) -> Callable[[Callable[..., HttpResponseBase]], Callable[..., HttpResponseBase]]:
    """`require_http_methods`, but only after ``lookup`` has found the object.

    ``lookup(request, *args, **kwargs)`` resolves what the route's ids name and
    raises `Http404` when they name nothing this caller may see. Only a found
    object is then held to ``request_method_list`` (405 with `Allow`, exactly as
    Django's decorator answers), and the view is called as
    ``view(request, found)``. So an unknown or foreign id is the same quiet 404
    on every verb — never a 405 that says the pair exists
    (tests/test_secres_b_cross_matter_ids.py) — while a found one still answers
    only the verbs declared (INV-07).

    The list stays in the wrapper's closure under Django's own name,
    ``request_method_list``, so the route walk in tests/test_decorator_order.py
    reads this declaration as it reads `require_safe`'s. Compose it below the
    refusal guard, like any method restriction (HR-16).
    """

    def decorator(view: Callable[..., HttpResponseBase]) -> Callable[..., HttpResponseBase]:
        @functools.wraps(view)
        def inner(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
            found = lookup(request, *args, **kwargs)
            if request.method not in request_method_list:
                return HttpResponseNotAllowed(request_method_list)
            return view(request, found)

        return inner

    return decorator

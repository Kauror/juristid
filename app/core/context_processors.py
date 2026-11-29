from __future__ import annotations

from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.functional import SimpleLazyObject

from app.accounts import admin_session, local_auth, shared_gate
from app.accounts.selectors import department_workers, persona_candidates
from app.core.authorization import (
    may_assign_work,
    may_write_business_content,
)


@lru_cache(maxsize=8)
def parse_built_at(raw: str) -> datetime | None:
    """The build stamp as an aware datetime, or nothing at all.

    Cached on the string rather than computed once at import, so that a test
    or a management command can change the setting and get the new answer
    without reaching into module state. The value cannot change while the
    process lives anyway: it describes the image the process was started from.

    A stamp that will not parse becomes ``None`` rather than reaching the page
    as raw text: the footer then links «Uuendused» with no date, and Haldus →
    Rakendus shows a dash. Their job is to answer "what is running here" quickly
    and correctly; half-legible output there costs more than a missing line,
    which at least prompts somebody to look.

    The image writes UTC. Rendering goes through Django's date filter, which
    converts to ``TIME_ZONE``, so both read in Tallinn time without the
    build having to know where it would be read.
    """
    try:
        parsed = parse_datetime((raw or "").strip())
    except ValueError:
        # Shaped like a datetime but not one — `2026-13-45T99:99:99Z`.
        return None
    if parsed is None:
        return None
    return parsed if timezone.is_aware(parsed) else parsed.replace(tzinfo=UTC)


def application(request: HttpRequest) -> dict[str, Any]:
    return {
        "application_name": settings.APPLICATION_NAME,
        "application_stage": settings.APPLICATION_STAGE,
        "application_environment": settings.APPLICATION_ENVIRONMENT,
        "application_revision": settings.APPLICATION_REVISION,
        "application_built_at": parse_built_at(settings.APPLICATION_BUILT_AT),
        "real_data_allowed": settings.REAL_DATA_ALLOWED,
        # The header renders differently for somebody who is past the shared
        # door but has chosen no persona: they get the department, and a clear
        # way to say whose work they want (Stage-2D auth brief 7).
        "auth_mode": shared_gate.current_mode(),
        "shared_gate_mode": shared_gate.is_shared_gate(),
        "gate_passed": shared_gate.has_passed(request),
        # The people the top-bar switcher may offer, and the one currently
        # selected. Both only ever reach a template in shared-gate mode, and the
        # queryset is lazy — the query runs when the popover is rendered and not
        # otherwise, so the other two modes pay nothing for it.
        #
        # The same central population the switch endpoint accepts a POST
        # against. Two lists that agree today are two lists that can stop
        # agreeing, and the one that matters is the endpoint's
        # (app/accounts/selectors.py, docs/adr/0034).
        # Lazy *and* materialised once. The switcher now names each person
        # relative to the others in the list (`app/accounts/naming.py`), so the
        # population is read once per row; a bare queryset would re-query each
        # time, and a plain `list()` would run the query on every request in
        # this mode whether or not the popover is ever rendered.
        "persona_candidates": (
            SimpleLazyObject(lambda: list(persona_candidates()))
            if shared_gate.is_shared_gate()
            else ()
        ),
        # The identifier rather than the object, because the popover compares it
        # against every row and `request.user` is already in the context under
        # its own name.
        "current_persona_id": _current_persona_id(request),
        # Personal sign-in (docs/adr/0145): false in every mode but
        # `local_password`, so the shared gate's bar renders exactly as before.
        "local_password_mode": local_auth.is_local_password(),
        # Whether this request has a verified administrator holding
        # `accounts.manage` — the personal sign-in under `local_password`, the
        # administrator session under the shared gate, never a persona
        # (docs/adr/0186). Lazy: asked only by a template that reads it, and the
        # pages behind it ask the same question again.
        "may_administer_accounts": SimpleLazyObject(
            lambda: admin_session.may_administer_accounts(request)
        ),
        # «Monitooring» on the bar (docs/adr/0219): the department head's, and
        # everyone's once the head opens it. Lazy: read only by the bar; for the
        # head it reads nothing, for anybody else whether the tab is open (one row).
        "show_monitooring": SimpleLazyObject(lambda: _show_monitooring(request)),
        # `can_read_opinion_archive` used to live here, for the second bar item
        # that opened the administrative archive browse. That item is gone —
        # one `Arvamused` destination, with the held corpus as its own tab
        # inside the workspace — and the tab is decided by the workspace, which
        # calls `may_read_archive` itself with the viewer it resolved
        # (app/submissions/workspace_views.py, docs/adr/0044). Nothing about
        # access moved: every archive view asks again and refuses a crafted URL
        # with a 403 regardless (app/legacy_import/opinion_access.py).
        #
        # Whether to offer "+ Uus teema" on the bar and in the empty states.
        # Same reasoning again, and the same predicate `matter_create` now
        # calls: a READER may read the register and change nothing in it, and
        # offering them a button that answers 404 is a page telling somebody to
        # try something it knows will fail (app/matters/views.py).
        "can_write_business_content": may_write_business_content(getattr(request, "user", None)),
        # Whether native Teema creation is withdrawn because Lovable numbers the
        # Teemad (docs/adr/0241, owner 2026-11-29): the «+ Uus teema» and
        # «Lisa saabunud materjal» buttons are hidden rather than leading to a
        # refusal. Lazy: one indexed read of the sync-control row, and only on a
        # page that draws such a button for somebody who may write.
        "native_creation_paused": SimpleLazyObject(_native_creation_paused),
        # The verified Lovable register address, for a discreet link where a
        # creation button would have been; empty unless the operator set an
        # https:// address (never invented).
        "lovable_register_url": _lovable_register_url(),
        # Whether to offer the Vastutaja controls. The `work.assign` capability,
        # which both lawyer roles hold by default; `assign_matter` refuses the
        # change for anybody it is withdrawn from (docs/adr/0145 §3).
        "can_assign_work": may_assign_work(getattr(request, "user", None)),
        # **The colleagues a first name is told apart among.** The department
        # calls each other by first name, so a surface naming a colleague in
        # passing — who wrote a `Tegevused` line, whose desk this is — says
        # `Marko`, not `Marko Udras` beside `Ireen` and `Sandra`; a first name
        # two colleagues share is lengthened by `name_among`, which also counts
        # the person being named, so a departed namesake is disambiguated too
        # (`app/accounts/naming.py`). Lazy and materialised once: one query on
        # a page that names somebody this way, none on any other.
        "colleagues": SimpleLazyObject(lambda: list(department_workers())),
    }


def _native_creation_paused() -> bool:
    from app.matters.creation_authority import native_creation_paused

    return native_creation_paused()


def _lovable_register_url() -> str:
    url = str(getattr(settings, "LOVABLE_REGISTER_URL", "") or "")
    return url if url.startswith("https://") else ""


def _show_monitooring(request: HttpRequest) -> bool:
    from app.register_watch import candidate_notices

    return candidate_notices.may_see(getattr(request, "user", None))


def _current_persona_id(request: HttpRequest) -> Any:
    """The selected persona's primary key, or nothing.

    `None` rather than the empty string: the template compares it with a row's
    `pk`, and a comparison against "" would be false for every row — which is
    correct today and silently correct for the wrong reason.
    """
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "pk", None)

"""Who was behind an audit row, and how much the system can say about it.

Every `ChangeEvent` and `SecurityAuditEvent` names an ``actor``: the account
the work is associated with. Under the shared gate that account is the persona
somebody *picked from a list* behind one department password, and a row that
said only «Marko» read as «Marko did this» — a claim the deployment cannot
support (docs/adr/0016, docs/adr/0180).

So every row written from now on also records, centrally, in
`app.audit.services`:

* **the method** — shared gate, personal password, Cloudflare Access, the
  development sign-in, or *system* when no request is behind the write (a
  management command, an import, a background job);
* **the assurance** — what that method proves about the person at that
  moment: nothing, the shared secret only, a personal password, a personal
  password and a second factor, an external identity provider;
* **the authenticated principal** — the account an individual sign-in proved,
  where one did. Never set under the shared gate: picking a persona proves
  nobody;
* **the acting persona** — whoever the session was acting as when the row was
  written, independently of the ``actor`` a caller passed (the ``actor``
  foreign key itself is unchanged, so workflow association is unchanged);
* **the correlation id** — one value for every row one request wrote
  (:class:`AuditContextMiddleware`), so a reader can put a request's rows back
  together. A background job queued by a request carries that request's id
  (:func:`correlated`). Outside both, the composer operation if there is one.

**Read at the moment of writing, not at the start of the request.** A request
can change what it is during its own course — the gate view opens the gate, a
persona choice logs a person in, a personal sign-in completes — and the row
must describe the state it was written in. The middleware therefore keeps the
*request*, and the provenance is derived from it when a row is written.

**Nothing historical is touched.** Rows written before this existed keep empty
values, which every reader treats as «not recorded» (``AuthMethod`` docs); no
migration infers an authentication nobody recorded.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest, HttpResponse

from app.audit.enums import AuthAssurance, AuthMethod
from app.audit.operations import current_operation_id

#: The request this execution context is serving, if any.
_current_request: ContextVar[HttpRequest | None] = ContextVar("audit_current_request", default=None)

#: The correlation id of this request, or of the request a background job was
#: queued by.
_current_correlation: ContextVar[uuid.UUID | None] = ContextVar(
    "audit_current_correlation", default=None
)

#: An approved MCP write being executed in this context (docs/adr/0189): the
#: principal the bearer token was issued to and the proposal's correlation id.
#: Set only by `mcp_write_context`, which the approval page's save
#: (`app.mcp_writes.approval`) wraps the canonical service call in.
_current_mcp_write: ContextVar[tuple[Any, uuid.UUID] | None] = ContextVar(
    "audit_current_mcp_write", default=None
)

#: What a history row adds after the name of a persona chosen behind the
#: shared gate. Says what happened — the name was *chosen* behind the shared
#: password — rather than claiming or denying who was at the keyboard.
SHARED_GATE_QUALIFIER = "valitud ühisparooliga"

#: What a history row adds after the name on a change an AI client prepared
#: and the person approved with their own authenticator (docs/adr/0189).
MCP_QUALIFIER = "ChatGPT kaudu, isiklikult kinnitatud"


@dataclass(frozen=True)
class Provenance:
    method: str
    assurance: str
    principal: Any = None
    persona: Any = None
    correlation_id: uuid.UUID | None = None


@contextmanager
def request_context(request: HttpRequest) -> Iterator[uuid.UUID]:
    """Make ``request`` the one every audit row written inside belongs to."""
    correlation = uuid.uuid4()
    request_token = _current_request.set(request)
    correlation_token = _current_correlation.set(correlation)
    try:
        yield correlation
    finally:
        _current_correlation.reset(correlation_token)
        _current_request.reset(request_token)


@contextmanager
def correlated(correlation_id: uuid.UUID | None) -> Iterator[None]:
    """Run outside a request — a background job — under a request's correlation id.

    The job is still *system* work: nobody's session is behind it. Only the id
    says which request queued it.
    """
    token = _current_correlation.set(correlation_id)
    try:
        yield
    finally:
        _current_correlation.reset(token)


@contextmanager
def mcp_write_context(principal: Any, correlation_id: uuid.UUID) -> Iterator[None]:
    """Every audit row written inside is an approved MCP write by ``principal``.

    The write gateway (`app.mcp_writes.commit`) wraps the canonical service
    call of an approved proposal in this: there is no request and no session
    in that process, and without it the rows would read as *system* work.
    ``principal`` is the account the verified bearer token was issued to — the
    person who approved the change with their own authenticator — and there
    is no persona, because no session chose one. ``correlation_id`` is the
    proposal's, so a reader can put the prepare, the approval, the commit and
    the business rows back together.
    """
    if principal is None or getattr(principal, "pk", None) is None:
        raise ValueError("An MCP write needs the verified principal.")
    token = _current_mcp_write.set((principal, correlation_id))
    correlation_token = _current_correlation.set(correlation_id)
    try:
        yield
    finally:
        _current_correlation.reset(correlation_token)
        _current_mcp_write.reset(token)


def current_request() -> HttpRequest | None:
    """The request this execution context is serving, or ``None`` outside one."""
    return _current_request.get()


def current_correlation_id() -> uuid.UUID | None:
    """This request's correlation id, a job's inherited one, or the composer operation."""
    return _current_correlation.get() or current_operation_id()


class AuditContextMiddleware:
    """Open the audit context for one request, and close it again.

    Wraps ``get_response`` rather than splitting set-up and tear-down across
    two hooks, for the reason `RequestScopeMiddleware` gives: the value lives in
    a `ContextVar`, a worker thread serves request after request, and a request
    left behind would put the next one's rows under its correlation id.
    """

    def __init__(self, get_response: Any) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        with request_context(request):
            return self.get_response(request)


def _authenticated_user(request: HttpRequest) -> Any:
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return user
    return None


def current_provenance() -> Provenance:
    """What this moment's audit row records about how its actor arrived."""
    correlation = current_correlation_id()
    mcp_write = _current_mcp_write.get()
    if mcp_write is not None:
        # Checked first: the gateway serves no request, and a request context
        # is never open around an MCP commit — if one were, the approved
        # write's principal is still who acted.
        principal, mcp_correlation = mcp_write
        return Provenance(
            method=AuthMethod.MCP,
            assurance=AuthAssurance.INDIVIDUAL_MFA,
            principal=principal,
            persona=None,
            correlation_id=mcp_correlation,
        )
    request = _current_request.get()
    if request is None:
        return Provenance(
            method=AuthMethod.SYSTEM,
            assurance=AuthAssurance.SYSTEM,
            correlation_id=correlation,
        )

    # Imported here: `app.accounts` writes audit rows through
    # `app.audit.services`, so a module-level import would be circular.
    from app.accounts import local_auth, shared_gate
    from app.accounts.enums import AuthMode

    user = _authenticated_user(request)
    mode = shared_gate.current_mode()
    if mode == AuthMode.SHARED_GATE:
        # A Haldus administration request acting through a verified
        # administrator session (docs/adr/0186): the principal is the person
        # who proved their own password and code, re-checked for this request;
        # the persona, if one is chosen, is recorded beside it and proves
        # nothing. Only requests that *act* through the session carry it — a
        # business page viewed while one is open stays a persona's row.
        from app.accounts import admin_session

        principal = admin_session.acting_principal(request)
        if principal is not None:
            return Provenance(
                method=AuthMethod.ADMINISTRATOR_SESSION,
                assurance=AuthAssurance.INDIVIDUAL_MFA,
                principal=principal,
                persona=user,
                correlation_id=correlation,
            )
        # The persona is recorded; a principal never is. Passing the gate
        # proves the shared password was known, not by whom.
        passed = hasattr(request, "session") and shared_gate.has_passed(request)
        return Provenance(
            method=AuthMethod.SHARED_GATE,
            assurance=AuthAssurance.SHARED_SECRET if passed else AuthAssurance.NONE,
            persona=user,
            correlation_id=correlation,
        )
    if mode == AuthMode.LOCAL_PASSWORD:
        if (
            user is not None
            and hasattr(request, "session")
            and local_auth.is_local_session(request)
        ):
            strong = local_auth.has_second_factor_session(request)
            return Provenance(
                method=AuthMethod.LOCAL_PASSWORD,
                assurance=(
                    AuthAssurance.INDIVIDUAL_MFA if strong else AuthAssurance.INDIVIDUAL_PASSWORD
                ),
                principal=user,
                persona=user,
                correlation_id=correlation,
            )
        return Provenance(
            method=AuthMethod.LOCAL_PASSWORD,
            assurance=AuthAssurance.NONE,
            correlation_id=correlation,
        )
    if mode == AuthMode.CLOUDFLARE_ACCESS:
        return Provenance(
            method=AuthMethod.CLOUDFLARE_ACCESS,
            assurance=AuthAssurance.EXTERNAL_IDP if user is not None else AuthAssurance.NONE,
            principal=user,
            persona=user,
            correlation_id=correlation,
        )
    # `AUTH_MODE=none`: the synthetic development sign-in. It names an account
    # and proves nothing about a person, so it has a persona and no principal.
    return Provenance(
        method=AuthMethod.DEV_LOGIN,
        assurance=AuthAssurance.NONE,
        persona=user,
        correlation_id=correlation,
    )


def actor_qualifier(auth_method: str | None) -> str:
    """What a history row says after the actor's name, or "".

    For the shared gate the name is a persona somebody chose, and the row must
    not read as a personally verified act. For an MCP write the change came
    through the person's AI client and they approved it themselves
    (docs/adr/0189). Rows written before provenance was recorded say nothing
    extra — exactly as they read before.
    """
    if auth_method == AuthMethod.SHARED_GATE:
        return SHARED_GATE_QUALIFIER
    if auth_method == AuthMethod.MCP:
        return MCP_QUALIFIER
    return ""


def actor_label(name: str, auth_method: str | None) -> str:
    """«Marko Mets (valitud ühisparooliga)», or the name alone."""
    qualifier = actor_qualifier(auth_method)
    if not name or not qualifier:
        return name
    return f"{name} ({qualifier})"


#: The `provenance_source` a write made by the Lovable synchronisation carries
#: (`app.legacy_import.lovable_sync.PROVENANCE_SOURCE`, docs/adr/0213 §10.9).
LOVABLE_SYNC_SOURCE = "LOVABLE_SYNC"

#: What a history row names as the actor of a write the synchronisation made.
#: Never a person: the sync writes with ``actor=None`` (LS-03).
LOVABLE_SYNC_ACTOR = "Lovable'i sünkroonimine"


def source_provenance(payload: Any) -> dict[str, Any] | None:
    """The source provenance an audit payload carries, or ``None``.

    Two spellings exist: nested under ``"provenance"`` (closures, steps, stage
    moves, reopenings, deadlines, dates) and spread into the payload itself
    (`assign_matter`, `set_matter_title`). Either way it names its
    ``provenance_source``; anything else is not a source write."""
    if not isinstance(payload, dict):
        return None
    nested = payload.get("provenance")
    if isinstance(nested, dict) and nested.get("provenance_source"):
        return nested
    if payload.get("provenance_source"):
        return payload
    return None


def source_actor_label(payload: Any) -> str:
    """«Lovable'i sünkroonimine» for a write the synchronisation made, else ""."""
    found = source_provenance(payload)
    if found is not None and found.get("provenance_source") == LOVABLE_SYNC_SOURCE:
        return LOVABLE_SYNC_ACTOR
    return ""

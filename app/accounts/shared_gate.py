"""The shared department gate, and the persona picked behind it.

A temporary development-phase authenticator with an honest name. It does two
separable things, and keeping them separable is the whole design:

**The gate** authenticates *the door*. One long password, supplied host-side,
hashed once at startup, compared in constant time, and rate limited with an
escalating per-client lockout. Passing it proves that somebody knows the
department's shared password.

**The persona** is a choice, not a claim. After the gate, a person picks whose
work they are looking at. That selection drives `Minu töö`, ownership filters
and profile context — and it is *not* evidence that the named human is at the
keyboard. Every audit row this mode produces says so, in the
``authenticated_via`` field, because a record that quietly reads as "Marko did
this" would be a lie the system told about itself (Stage-2D auth brief 5).

Nothing here changes business authorization. The persona goes into
`request.user` exactly as any other sign-in would, and `scope_for_user` decides
what they may see. With no persona selected nothing is readable: `viewer` hands
out a sentinel whose scope is empty, and the business pages send the visitor to
the persona chooser (docs/adr/0181, app/core/authorization.py).

The password's plaintext lives in this process's environment and in nothing
else. It is not written to the database, not logged, not rendered, and not
reachable from the client.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    load_backend,
)
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.db import transaction
from django.http import HttpRequest
from django.middleware.csrf import rotate_token
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from app.accounts import known_browser
from app.accounts.enums import AUTHENTICATED_VIA, AuthMode
from app.core.client_ip import client_ip

logger = logging.getLogger(__name__)

#: Session keys. Namespaced so nothing else can collide with them, and so a
#: `grep` for the gate finds every place its state is touched.
GATE_PASSED_AT = "shared_gate:passed_at"
GATE_LAST_SEEN = "shared_gate:last_seen"
GATE_PERSONA_CHOSEN_AT = "shared_gate:persona_chosen_at"
#: Which shared password this session was opened under — a keyed digest of it,
#: never the password or its hash (`credential_version`, docs/adr/0183).
GATE_CREDENTIAL = "shared_gate:credential"

#: The HMAC's purpose string. Changing it would end every open gate session.
_CREDENTIAL_SALT = "app.accounts.shared_gate.credential_version"

#: How stale the last-activity stamp may get before a request rewrites it. The
#: idle clock is therefore up to this much early, never late, and an ordinary
#: page view does not save the session every time.
LAST_SEEN_RESOLUTION = timedelta(minutes=5)

#: Paths that answer before the gate. Kept to exactly what the platform needs:
#: a health check the container runtime calls, and the static files Whitenoise
#: serves. Everything else is behind the password.
EXEMPT_PREFIXES = ("/healthz", "/static/")

#: The MCP authorization server's machine endpoints (docs/adr/0185 §4): its
#: RFC 8414 metadata, the token endpoint and the revocation endpoint. The
#: client's backend calls them, never a browser session, and they authenticate
#: the *client* themselves — a gate password or a persona would mean nothing to
#: them. Exempt by exact path, never by prefix, and only while MCP access is
#: switched on; the browser half (`/oauth/authorize`, the enrolment page) stays
#: behind the gate and a persona like every other page.
_MACHINE_ROUTES = (
    "mcp_access:authorization_server_metadata",
    "mcp_access:token",
    "mcp_access:revoke",
)
#: The MCP browser pages a client or an operator sends somebody to from
#: outside. A visitor stopped at the gate on the way comes back to them, query
#: string and all; every other page keeps landing where it always has.
_GATE_RETURN_ROUTES = ("mcp_access:authorize", "mcp_access:enrol")


@dataclass(frozen=True)
class AttemptOutcome:
    """What one password attempt came to.

    ``reason`` is ``"locked_out"`` or ``"bad_password"`` when the attempt was
    refused, for the audit row; the page never shows it. ``wait`` is the lockout
    the client is now under, in seconds, or 0. ``lockout`` names that lockout for
    an attempt refused because of it.
    """

    passed: bool
    reason: str = ""
    wait: int = 0
    lockout: str = ""


#: How many attempts refused by one lockout get an audit row of their own.
LOCKED_OUT_ROWS = 20


def deserves_a_row(request: HttpRequest, outcome: AttemptOutcome) -> bool:
    """Whether a refused attempt is written to the security audit.

    Every wrong password is: there are at most `SHARED_GATE_MAX_ATTEMPTS` of them
    before a lockout. Of the attempts a lockout refuses without looking at them,
    the first `LOCKED_OUT_ROWS` are. The count is a cache entry that lasts as long
    as the lockout; losing it costs a few more rows and nothing else.
    """
    if not outcome.lockout:
        return True
    key = f"shared-gate-refused:{_counters(request)[0].key}:{outcome.lockout}"
    if cache.add(key, 1, timeout=outcome.wait + 60):
        return True
    try:
        return cache.incr(key) <= LOCKED_OUT_ROWS
    except ValueError:
        return True


# -- the MCP authorization server's exact-path exemptions --------------------


@functools.cache
def _route_paths(routes: tuple[str, ...]) -> frozenset[str]:
    from django.urls import reverse

    return frozenset(reverse(name) for name in routes)


def _mcp_enabled() -> bool:
    return bool(getattr(settings, "MCP_ENABLED", False))


def is_machine_endpoint(path: str) -> bool:
    """Whether ``path`` is exactly one of the MCP machine endpoints, while MCP is on."""
    return _mcp_enabled() and path in _route_paths(_MACHINE_ROUTES)


def gate_return_target(request: HttpRequest) -> str:
    """Where to come back to after the gate: an MCP browser page's full path, or ""."""
    if request.method != "GET" or not _mcp_enabled():
        return ""
    if request.path not in _route_paths(_GATE_RETURN_ROUTES):
        return ""
    return request.get_full_path()


# -- the mode --------------------------------------------------------------


def current_mode() -> str:
    raw = (getattr(settings, "AUTH_MODE", "") or AuthMode.NONE).strip().lower()
    return raw if raw in AuthMode.values else AuthMode.NONE


def is_shared_gate() -> bool:
    return current_mode() == AuthMode.SHARED_GATE


def authenticated_via() -> str:
    """What this deployment is entitled to say about how somebody arrived."""
    return AUTHENTICATED_VIA.get(AuthMode(current_mode()), "NONE")


# -- the password ----------------------------------------------------------


def configured_password() -> str:
    return getattr(settings, "SHARED_GATE_PASSWORD", "") or ""


@functools.lru_cache(maxsize=4)
def _hash_for(raw: str) -> str:
    """The configured password's hash, computed once per process.

    Django's hasher, so the comparison is the framework's constant-time one
    against a salted PBKDF2 digest rather than something hand-rolled. Cached on
    the plaintext rather than at import so that a test can change the setting
    and get the new answer, and so the (deliberately expensive) hashing happens
    once instead of on every request.

    The plaintext is a function argument and a cache key inside this process.
    It is never returned, stored, or rendered.

    PBKDF2 by name rather than "whatever `PASSWORD_HASHERS` lists first". The
    first hasher became Argon2id for personal passwords (docs/adr/0145), and
    the gate's cost, memory use and behaviour are not something that change
    should have been able to move: the shared gate hashes exactly as it did.
    """
    return make_password(raw, hasher="pbkdf2_sha256")


def verify_password(supplied: str) -> bool:
    """Constant-time check of one attempt against the configured password."""
    configured = configured_password()
    if not configured:
        # An unconfigured gate opens for nobody. A deployment that reaches this
        # is already refused by the system checks (juristid.E009); returning
        # False as well means a misconfiguration cannot become an open door.
        return False
    return check_password(supplied, _hash_for(configured))


def credential_version() -> str:
    """Which shared password is configured now, as a value a session may keep.

    A session that passed the gate records this, and `has_passed` compares it on
    every request. Rotating `JURISTID_SHARED_GATE_PASSWORD` changes it, so every
    session opened under the old password stops passing at its next request —
    in every worker, because the value is derived from configuration and from
    nothing a process remembers (csf_19450e2c, docs/adr/0183).

    **Keyed, truncated, and never the hash.** An HMAC-SHA256 under the
    deployment's `SECRET_KEY` with its own purpose string, cut to 128 bits. The
    session table is a database table like any other, and an unkeyed digest of
    the password stored in it would be something to guess the password against
    offline; this one says nothing about the password to anybody without the
    secret key. `_hash_for`'s PBKDF2 digest cannot serve: its salt is random per
    process, so two workers would disagree about the same password.

    An unconfigured gate has no version, and "" never matches a session.
    """
    configured = configured_password()
    if not configured:
        return ""
    digest = salted_hmac(_CREDENTIAL_SALT, configured, algorithm="sha256")
    return digest.hexdigest()[:32]


def credential_is_current(request: HttpRequest) -> bool:
    """Whether this session was opened under the password configured now."""
    stored = request.session.get(GATE_CREDENTIAL)
    current = credential_version()
    if not current or not isinstance(stored, str) or not stored:
        return False
    return hmac.compare_digest(stored, current)


def opened_under_another_password(request: HttpRequest) -> bool:
    """Whether this session passed the gate under a password no longer configured.

    Also true for a session opened before sessions recorded the version at all:
    nothing can tell which password that was, and a session that cannot show it
    was opened under the current one is treated as opened under an old one.
    """
    return bool(request.session.get(GATE_PASSED_AT)) and not credential_is_current(request)


# -- who is knocking -------------------------------------------------------


def client_key(request: HttpRequest) -> str:
    """A stable, non-identifying key for the throttle.

    The address is `app.core.client_ip.client_ip`'s, the same one the audit row
    for this attempt records (JOPS-008). Behind the tunnel that is
    `CF-Connecting-IP`, the only thing that distinguishes callers. The throttle
    is a rate limit, not identity: an attacker who could vary the address still
    has to guess a long password one request at a time.

    Counted per `throttle.counting_unit` — an IPv4 address, an IPv6 /64 — the
    unit the personal sign-in throttle already counts, so a subscriber's prefix
    is one client here too (security review 2026-10-29, A-01).
    """
    from app.accounts.throttle import counting_unit

    return key_for_address(counting_unit(client_ip(request) or "") or "unknown")


def key_for_address(address: str) -> str:
    """The throttle key for one address.

    Hashed with the deployment's secret so the throttle table holds no address
    in the clear: it is operational state, not an access log, and the access log
    already exists next to it.
    """
    digest = hmac.new(settings.SECRET_KEY.encode("utf-8"), address.encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()[:64]


# -- throttling ------------------------------------------------------------

#: How many times one client's limit all marked browsers on one network have together.
KNOWN_BROWSERS_FACTOR = 4


@dataclass(frozen=True)
class _Counter:
    """One row a wrong password is counted on, and how many it takes to lock it."""

    key: str
    max_attempts: int


def _counters(request: HttpRequest) -> tuple[_Counter, ...]:
    """Where this attempt is counted, in the order the rows are locked.

    A browser without a mark is counted with its network, as always. A marked one
    (`known_browser`) has a counter of its own, and beside it one that all marked browsers
    on its network share. Neither touches the network's own counter, so one person's wrong
    passwords never make a colleague wait.
    """
    limit = settings.SHARED_GATE_MAX_ATTEMPTS
    network = client_key(request)
    mark = known_browser.mark_of(request)
    if not mark:
        return (_Counter(network, limit),)
    return (
        _Counter(key_for_address(f"browser:{mark}"), limit),
        _Counter(key_for_address(f"browsers-on:{network}"), limit * KNOWN_BROWSERS_FACTOR),
    )


def attempt(request: HttpRequest, supplied: str) -> AttemptOutcome:
    """Spend one attempt: check the lockout, verify the password, record the result.

    **One step, under this client's row lock.** The lockout used to be read
    without a lock, the password verified, and only the *failure* counted under
    the lock. Attempts fired together all read "not locked", all had their
    password checked, and queued up only to be counted — so the attempt that
    reached the limit armed the lockout after every attempt already in flight
    had been verified, and a burst of parallel connections got
    max(limit, parallelism) guesses per window rather than the limit (ENG-070).

    Now the row is taken before anything is decided. Attempts from one client
    take turns through check, verification and count, so the attempt after the
    one that armed the lockout finds it armed and is refused without its
    password ever being checked. The limit is exactly `SHARED_GATE_MAX_ATTEMPTS`
    verifications, however the attempts arrive: the one that reaches the limit
    is verified and arms the lockout, and every later one waits it out.

    The lock is held while the password hash runs. That is deliberate and it is
    bounded: the row is one client's, so it serialises one client's attempts
    against each other and nobody else's (see `_locked_throttle` on why the lock
    is a row and never the table). A request that finds the client locked out is
    refused before verification, so it holds the row only for a read.

    A correct password clears the client's state inside the same step, which is
    what stops a request that was already locked out from resetting the counter
    merely because it happened to carry the right password: it never reaches
    the check.

    A browser that has opened the gate before takes two rows, its own and then the one
    all such browsers on its network share (`_counters`). Everything above holds for each:
    either lockout refuses the attempt unverified, a wrong password counts on both, and the
    order is always the same, so no two attempts wait for each other in a circle.
    """
    with transaction.atomic():
        counted = [(_locked_throttle(row.key), row.max_attempts) for row in _counters(request)]
        record = max((row for row, _limit in counted), key=lambda row: row.seconds_remaining())
        remaining = record.seconds_remaining()
        if remaining:
            until = record.locked_until
            return AttemptOutcome(
                passed=False,
                reason="locked_out",
                wait=remaining,
                lockout=f"{until.timestamp():.6f}" if until else "",
            )
        if not verify_password(supplied):
            wait = max(
                row.register_failure(
                    max_attempts=max_attempts,
                    base_seconds=settings.SHARED_GATE_LOCKOUT_SECONDS,
                    ceiling_seconds=settings.SHARED_GATE_MAX_LOCKOUT_SECONDS,
                )
                for row, max_attempts in counted
            )
            return AttemptOutcome(passed=False, reason="bad_password", wait=wait)
        record_success(request)
    return AttemptOutcome(passed=True)


def _locked_throttle(key: str) -> Any:
    """This client's throttle row, created if absent, held under its own lock.

    Per client, never global: a global counter would let one stranger lock the
    department out of its own system (Stage-2D auth brief 9). The lock is on
    **one row** for the same reason. Two attempts against the same client key
    take turns, so none of them counts from a value another is replacing
    (SEC-01), while a different client key is a different row and waits for
    nobody.

    `FOR UPDATE` rather than the `FOR NO KEY UPDATE` that `app.matters.locks`
    argues for: nothing references a throttle row, so there is no insert to let
    past. The table sits outside the Matter → Submission → Document order and
    nothing else locks it.

    Two statements rather than one, in this order, because each ordering closes
    a different race and only this one closes both.

    ``get_or_create`` first, so two *first* attempts from one client cannot lose
    each other. Django runs the insert in its own savepoint and re-reads on a
    unique-key collision, so the loser continues instead of surfacing a database
    error to somebody who merely mistyped a password — and the winner's row is
    then what both of them lock.

    The locking read second, because the row returned above was read without a
    lock and may already be superseded. A transaction that waited here was by
    definition waiting for another writer, and a lock that only delays a stale
    read closes nothing (`app.matters.locks`).

    Between those two statements the row can *disappear*: a correct password
    from the same client deletes it, which is `record_success` doing exactly
    what it is for. That must not become a 500 on the sign-in page, so absence
    is tolerated and the row is made again. The second pass cannot fail — a row
    this transaction created is one no other transaction can delete until this
    one commits — which is why the bound is two and not a retry loop.
    """
    from app.accounts.models import SharedGateThrottle

    for _ in range(2):
        SharedGateThrottle.objects.get_or_create(client_key=key)
        record = SharedGateThrottle.objects.select_for_update().filter(client_key=key).first()
        if record is not None:
            return record
    # Unreachable for the reason the docstring gives. Deliberately without the
    # client key in it: the key is a hash rather than an address, but an
    # exception message is the wrong place to carry either.
    raise SharedGateThrottle.DoesNotExist(  # pragma: no cover - see the docstring
        "the throttle row was deleted twice while this attempt was being counted"
    )


def record_success(request: HttpRequest) -> None:
    from app.accounts.models import SharedGateThrottle

    for row in _counters(request):
        SharedGateThrottle.objects.filter(client_key=row.key).delete()


# -- session state ---------------------------------------------------------


def _stamp(request: HttpRequest, key: str) -> datetime | None:
    """A session timestamp, or None when it is absent or not an aware timestamp.

    A session value that is not a timestamp is not a pass. Sessions are signed,
    so this means a code change rather than tampering — and either way the
    answer is "ask for the password again".
    """
    raw = request.session.get(key)
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if timezone.is_naive(stamp):
        return None
    return stamp


def has_passed(request: HttpRequest) -> bool:
    """Whether this session is behind the gate, inside both of its limits.

    **Absolute:** `SHARED_GATE_SESSION_SECONDS` (12 hours) since the password
    was typed, however busy the session has been.

    **Idle:** `SHARED_GATE_IDLE_SECONDS` (8 hours, owner decision D11 of
    2026-10-17) since the last request. A session opened before the idle clock
    existed has no stamp and is measured from the password instead. A stamp
    that is present and unreadable is no pass.

    **The password it was opened under:** the one configured now
    (`credential_is_current`, docs/adr/0183). Rotating the shared password ends
    every session opened under the old one.
    """
    if not is_shared_gate():
        return False
    if not credential_is_current(request):
        return False
    passed_at = _stamp(request, GATE_PASSED_AT)
    if passed_at is None:
        return False
    now = timezone.now()
    if now - passed_at >= timedelta(seconds=settings.SHARED_GATE_SESSION_SECONDS):
        return False
    if request.session.get(GATE_LAST_SEEN) is None:
        last_seen = passed_at
    else:
        stamp = _stamp(request, GATE_LAST_SEEN)
        if stamp is None:
            return False
        last_seen = stamp
    return now - last_seen < timedelta(seconds=settings.SHARED_GATE_IDLE_SECONDS)


def note_activity(request: HttpRequest) -> None:
    """Restart the idle clock, at most once every `LAST_SEEN_RESOLUTION`.

    Called by the middleware for a request that is behind the gate. Writing on
    every request would save the session on every page view; the coarser stamp
    costs at most a few minutes of the eight hours.
    """
    seen = _stamp(request, GATE_LAST_SEEN)
    now = timezone.now()
    if seen is None or now - seen >= LAST_SEEN_RESOLUTION:
        request.session[GATE_LAST_SEEN] = now.isoformat()


@dataclass(frozen=True)
class GatePass:
    """What a session's pass consisted of, carried across `login` / `logout`.

    The time the password was typed and the password version it was typed
    against travel together, so nothing that re-opens the gate for a persona
    change can carry one without the other.
    """

    passed_at: str | None
    credential: str | None


def current_pass(request: HttpRequest) -> GatePass:
    """This session's pass, to hand back to `open_gate` after `login` / `logout`."""
    credential = request.session.get(GATE_CREDENTIAL)
    return GatePass(
        passed_at=gate_passed_at(request),
        credential=credential if isinstance(credential, str) and credential else None,
    )


def open_gate(request: HttpRequest, *, carried: GatePass | None = None) -> None:
    """Record that this session passed, and give it a new session identifier.

    `cycle_key` rotates the identifier while keeping the session's contents,
    which is what stops a fixated identifier handed to somebody beforehand from
    becoming an authenticated one afterwards.

    ``carried`` carries the original pass across a persona change: `login` and
    `logout` replace the session, and re-opening the gate with *now* would have
    restarted the 12-hour absolute clock every time somebody picked a name.
    Picking a name is not typing the password. Only the gate view, which has
    just checked the password, opens it with a fresh time **and the current
    password version**. A carried pass keeps the version it was opened under —
    never the current one — so a persona change cannot launder a session from
    before a rotation into one after it, and a carried pass with no version
    stays one that `has_passed` refuses (docs/adr/0183). The idle clock does
    restart: a persona change is a request like any other.

    A fresh pass also rotates the CSRF secret, as Django's `login()` does at
    the persona step: a CSRF cookie planted before the password (a sibling
    host of the domain, a shared browser) must not stay valid for the POSTs a
    gate session makes before it picks a name (security review 2026-10-29,
    A-02). A carried pass is not a sign-in and rotates nothing of its own.
    """
    request.session.cycle_key()
    now = timezone.now().isoformat()
    if carried is None:
        rotate_token(request)
        passed_at, credential = now, credential_version()
    else:
        passed_at, credential = carried.passed_at or now, carried.credential or ""
    request.session[GATE_PASSED_AT] = passed_at
    request.session[GATE_LAST_SEEN] = now
    if credential:
        request.session[GATE_CREDENTIAL] = credential
    else:
        request.session.pop(GATE_CREDENTIAL, None)
    request.session.set_expiry(settings.SHARED_GATE_SESSION_SECONDS)


def gate_passed_at(request: HttpRequest) -> str | None:
    """The stored time of this session's pass."""
    raw = request.session.get(GATE_PASSED_AT)
    return raw if isinstance(raw, str) and raw else None


def close_gate(request: HttpRequest) -> None:
    for key in (GATE_PASSED_AT, GATE_LAST_SEEN, GATE_PERSONA_CHOSEN_AT, GATE_CREDENTIAL):
        request.session.pop(key, None)


def note_persona_chosen(request: HttpRequest) -> None:
    request.session[GATE_PERSONA_CHOSEN_AT] = timezone.now().isoformat()


def read_persona(request: HttpRequest) -> None:
    """Read the persona without ending the session when its account has changed.

    Django ends a session whose stored account hash no longer matches: right for
    somebody who signed in with their own password, wrong here. The persona was
    chosen, not proved (docs/adr/0016), so a role, an address or a password
    changed in Haldus says nothing about whether this browser passed the gate. The
    account is read afresh on every request, so its new role holds at once;
    whether it may still be chosen is the middleware's next question. An
    administrator session has a binding of its own (app/accounts/admin_session.py).

    Asked before anything reads ``request.user``. The answer is left where
    Django's own `get_user` keeps it, so the account is read once.
    """
    session = request.session
    if hasattr(request, "_cached_user") or not session.get(HASH_SESSION_KEY):
        return
    backend = str(session.get(BACKEND_SESSION_KEY) or "")
    if backend not in settings.AUTHENTICATION_BACKENDS:
        return
    user: Any = load_backend(backend).get_user(session.get(SESSION_KEY))
    if user is None:
        return
    current = user.get_session_auth_hash()
    if not constant_time_compare(session[HASH_SESSION_KEY], current):
        session[HASH_SESSION_KEY] = current
    request._cached_user = user  # type: ignore[attr-defined]


# -- what the request may see ----------------------------------------------


def viewer(request: HttpRequest) -> Any:
    """Who to authorize this request as.

    The selected persona if there is one. Otherwise the department viewer: a
    sentinel that `scope_for_user` maps to the empty scope (docs/adr/0181).

    Deliberately not `request.user`. The sentinel is not a `User`, cannot be
    written to a foreign key, and never becomes an actor on an audit row — a
    visitor with no persona reads nothing and authors nothing.
    """
    from app.core.authorization import DEPARTMENT_VIEWER

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return user
    return DEPARTMENT_VIEWER


def audit_detail(request: HttpRequest, **extra: Any) -> dict[str, Any]:
    """The provenance every audit row in this mode carries.

    `acting_as_user` is the persona somebody selected. `authenticated_via` says
    how much that is worth. Recording only the first would be a claim this
    deployment cannot support (Stage-2D auth brief 5).
    """
    user = getattr(request, "user", None)
    acting = str(user.pk) if user is not None and user.is_authenticated else None
    return {
        "authenticated_via": authenticated_via(),
        "acting_as_user": acting,
        **extra,
    }

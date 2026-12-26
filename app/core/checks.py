"""Deployment-safety system checks.

These exist so a misconfigured process refuses to start rather than quietly
running with a development shortcut enabled.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.db import DatabaseError

from app.core import outbound

#: The roles `JURISTID_PROCESS_ROLE` may name (config/settings.py). Empty is the
#: browser application and its workers; `web` and `worker` say the same thing
#: explicitly; `mcp` is the read-only MCP server (docs/adr/0185); `mcp_writer`
#: is the MCP write gateway (docs/adr/0189), the one process that executes an
#: approved MCP proposal; `migrate` is the compose `migrate` service, the one
#: process that may SET ROLE to the owner (database-role cutover, juristid.E059).
KNOWN_PROCESS_ROLES = frozenset({"", "web", "worker", "mcp", "mcp_writer", "migrate"})

#: The two processes that answer bearer tokens and serve no browser.
MCP_PROCESS_ROLES = frozenset({"mcp", "mcp_writer"})


#: Set to `deployed` on every service of a deployed stack (also config/test_safety.py).
RUNTIME_MARKER = "JURISTID_RUNTIME"


def _process_role() -> str:
    return (getattr(settings, "JURISTID_PROCESS_ROLE", "") or "").strip().lower()


def _is_mcp_process() -> bool:
    """An MCP process — the read-only server or the write gateway — which serves no browser.

    Only the checks about what the *browser* depends on — the gate password and
    its throttle, the second factor's key — are skipped for it, because it has
    neither a gate nor a sign-in page: it answers bearer tokens and nothing else.
    Every other check still applies, and `_process_role_problems` adds what this
    process depends on instead (docs/adr/0185 §6). The write gateway
    (`mcp_writer`, docs/adr/0189) is the same kind of process: bearer tokens
    forwarded by `mcp`, no gate, no sign-in page, no second factor to open.
    """
    return _process_role() in MCP_PROCESS_ROLES


@register()
def check_runtime_safety(app_configs: Any, **kwargs: Any) -> list[Error | Warning]:
    problems: list[Error | Warning] = []

    if not settings.DEBUG and settings.SECRET_KEY == settings.DEV_INSECURE_SECRET_KEY:
        problems.append(
            Error(
                "The development SECRET_KEY is in use with DEBUG off.",
                hint="Set DJANGO_SECRET_KEY to a real secret.",
                id="juristid.E001",
            )
        )

    if settings.DEV_LOGIN_ENABLED and not settings.DEBUG:
        problems.append(
            Error(
                "DEV_LOGIN_ENABLED is on outside a development environment.",
                hint="Synthetic local sign-in is only permitted with DJANGO_DEBUG on.",
                id="juristid.E002",
            )
        )

    if settings.DEV_LOGIN_ENABLED and settings.REAL_DATA_ALLOWED:
        problems.append(
            Error(
                "DEV_LOGIN_ENABLED must never be combined with REAL_DATA_ALLOWED.",
                hint=(
                    "Real Koda or member data may only exist behind a real authenticator "
                    "(AUTH_MODE shared_gate, cloudflare_access or local_password), never "
                    "behind the synthetic sign-in."
                ),
                id="juristid.E003",
            )
        )

    if settings.REAL_DATA_ALLOWED and settings.DEBUG:
        problems.append(
            Error(
                "REAL_DATA_ALLOWED must never be combined with DJANGO_DEBUG.",
                id="juristid.E004",
            )
        )

    problems.extend(_authentication_problems())
    problems.extend(_real_data_secret_problems())
    problems.extend(_environment_hygiene_problems())
    problems.extend(_process_role_problems())

    engine = settings.DATABASES["default"]["ENGINE"]
    if engine != "django.db.backends.postgresql":
        problems.append(
            Error(
                f"Unsupported database engine {engine!r}; PostgreSQL 18+ is required.",
                id="juristid.E005",
            )
        )

    return problems


#: Every secret in the deployment templates (`deploy/*/.env.example`) is a
#: placeholder starting with this. The repository is public, so a placeholder
#: left in a real environment file is a secret the whole internet knows.
TEMPLATE_PLACEHOLDER_PREFIX = "replace-me"

#: Django's own `--deploy` floor for SECRET_KEY (security.W009), as an error
#: where real data is. The template generates 88 characters.
MINIMUM_REAL_DATA_SECRET_KEY_LENGTH = 50

#: The gate password on real data. `juristid.E011`'s 12 stays the floor for the
#: mode everywhere; real data asks for more, and the template generates 32.
MINIMUM_REAL_DATA_SHARED_GATE_LENGTH = 16

#: The database password on real data. The template generates 48.
MINIMUM_REAL_DATA_DATABASE_PASSWORD_LENGTH = 16


def _real_data_secrets() -> dict[str, str]:
    """The host-side secrets a real-data process holds, by environment variable.

    Every message built from these names the variable, never its value.
    """
    from app.accounts import shared_gate

    return {
        "DJANGO_SECRET_KEY": settings.SECRET_KEY or "",
        "JURISTID_SHARED_GATE_PASSWORD": shared_gate.configured_password(),
        "POSTGRES_PASSWORD": str(settings.DATABASES["default"].get("PASSWORD") or ""),
        "LOCAL_AUTH_MFA_ENCRYPTION_KEY": getattr(settings, "LOCAL_AUTH_MFA_ENCRYPTION_KEY", "")
        or "",
        "DJANGO_EMAIL_HOST_PASSWORD": getattr(settings, "EMAIL_HOST_PASSWORD", "") or "",
    }


def _real_data_secret_problems() -> list[Error | Warning]:
    """Real data behind secrets that are real (JOPS-003).

    The template's placeholders are long enough to pass `juristid.E011` and are
    not the development key `juristid.E001` knows, so a copied `.env.example`
    with one value left unfilled passed every check and served real data behind
    a password published in the repository. Only with REAL_DATA_ALLOWED: the
    development and rehearsal stacks keep their short synthetic values.
    """
    if not settings.REAL_DATA_ALLOWED:
        return []

    from app.accounts import shared_gate
    from app.accounts.enums import AuthMode

    problems: list[Error | Warning] = []
    secrets = _real_data_secrets()

    placeholders = sorted(
        name
        for name, value in secrets.items()
        if value.strip().lower().startswith(TEMPLATE_PLACEHOLDER_PREFIX)
    )
    if placeholders:
        problems.append(
            Error(
                f"Template placeholders are in use on a real-data deployment: "
                f"{', '.join(placeholders)}.",
                hint=(
                    "Every `replace-me…` value in .env.example is public. Generate each "
                    "secret as the template's header says and put it in the host-side "
                    "environment file."
                ),
                id="juristid.E016",
            )
        )

    if len(secrets["DJANGO_SECRET_KEY"]) < MINIMUM_REAL_DATA_SECRET_KEY_LENGTH:
        problems.append(
            Error(
                f"DJANGO_SECRET_KEY is shorter than {MINIMUM_REAL_DATA_SECRET_KEY_LENGTH} "
                "characters on a real-data deployment.",
                hint="Generate it with `openssl rand -base64 64`.",
                id="juristid.E017",
            )
        )

    gate = secrets["JURISTID_SHARED_GATE_PASSWORD"]
    if (
        shared_gate.current_mode() == AuthMode.SHARED_GATE
        and gate
        and len(gate) < MINIMUM_REAL_DATA_SHARED_GATE_LENGTH
    ):
        problems.append(
            Error(
                f"The shared gate password is shorter than {MINIMUM_REAL_DATA_SHARED_GATE_LENGTH} "
                "characters on a real-data deployment.",
                hint=(
                    "One password stands in front of the whole register. Generate it with "
                    "`openssl rand -base64 24`."
                ),
                id="juristid.E018",
            )
        )

    if len(secrets["POSTGRES_PASSWORD"]) < MINIMUM_REAL_DATA_DATABASE_PASSWORD_LENGTH:
        problems.append(
            Error(
                f"POSTGRES_PASSWORD is shorter than {MINIMUM_REAL_DATA_DATABASE_PASSWORD_LENGTH} "
                "characters on a real-data deployment.",
                hint="Generate it with `openssl rand -base64 36`.",
                id="juristid.E019",
            )
        )

    return problems


def _environment_hygiene_problems() -> list[Error | Warning]:
    """A boolean nobody spelled the way `config/env.py` reads booleans.

    Anything unrecognised is read as false. That is the safe direction — every
    flag here is dangerous only when true — and it is a silent one:
    `REAL_DATA_ALLOWED=enabled` and `REAL_DATA_ALLOWED=0` behave identically and
    look nothing alike to the person who typed one of them.

    A warning rather than an error, because the fallback is safe and refusing to
    start over a typo in a flag that is already off would be worse than saying
    so. The values are flags, never secrets, so naming them is safe.
    """
    from app.core.deployment import unparseable_boolean_variables

    unparseable = unparseable_boolean_variables()
    if not unparseable:
        return []

    named = ", ".join(f"{name}={value!r}" for name, value in sorted(unparseable.items()))
    return [
        Warning(
            f"Environment variables that are neither true nor false: {named}.",
            hint=(
                "They are being read as false. Use 1/0, true/false, yes/no or on/off "
                "(config/env.py)."
            ),
            id="juristid.W015",
        )
    ]


def _authentication_problems() -> list[Error | Warning]:
    """Whether this deployment has an authenticator worth the data behind it.

    The rule is not "some authenticator is configured" but "the configured mode
    is one this data may sit behind, and every safeguard that mode depends on is
    actually present". The shared gate counts as an authenticator for real data
    *only* with all of its safeguards — a long secret supplied host-side, no
    debug output, and no synthetic sign-in beside it. Loosening any of those
    turns a door with a lock into a door with a sign on it
    (Stage-2D auth brief 3, docs/adr/0016).
    """
    from app.accounts import shared_gate
    from app.accounts.enums import AuthMode

    problems: list[Error | Warning] = []
    mode = shared_gate.current_mode()

    if (getattr(settings, "AUTH_MODE", "") or "").strip().lower() not in AuthMode.values:
        problems.append(
            Error(
                f"AUTH_MODE={settings.AUTH_MODE!r} is not a mode this application has.",
                hint=f"One of: {', '.join(AuthMode.values)}.",
                id="juristid.E009",
            )
        )

    if settings.REAL_DATA_ALLOWED and mode == AuthMode.NONE:
        problems.append(
            Error(
                "REAL_DATA_ALLOWED is on with no authenticator in front of it.",
                hint=(
                    "Set AUTH_MODE to shared_gate, cloudflare_access or (after the activation "
                    "runbook) local_password. Real member material must not be served to "
                    "whoever reaches the port."
                ),
                id="juristid.E006",
            )
        )

    if mode == AuthMode.CLOUDFLARE_ACCESS and not (
        settings.CF_ACCESS_TEAM_DOMAIN and settings.CF_ACCESS_AUDIENCE
    ):
        problems.append(
            Error(
                "AUTH_MODE is cloudflare_access but the team domain or audience is missing.",
                hint=(
                    "Without an audience tag, a token minted for any other application "
                    "on the same Cloudflare team would verify here."
                ),
                id="juristid.E007",
            )
        )

    if mode != AuthMode.NONE and settings.DEV_LOGIN_ENABLED:
        problems.append(
            Error(
                "DEV_LOGIN_ENABLED must not be combined with a real authenticator.",
                hint="A passwordless sign-in page behind a gate is a way around the gate.",
                id="juristid.E008",
            )
        )

    # The gate and its per-client throttle live in the browser application. The
    # MCP process serves neither, holds no gate password (juristid.E046 refuses
    # one) and is reached only through bearer tokens, so neither set applies.
    if mode == AuthMode.SHARED_GATE and not _is_mcp_process():
        problems.extend(_shared_gate_problems())

    if mode == AuthMode.LOCAL_PASSWORD:
        problems.extend(_local_password_problems())

    if not _is_mcp_process():
        problems.extend(_client_address_problems(mode))
    problems.extend(_account_email_problems(mode))

    return problems


def _throttle_needs_the_client_address(mode: str) -> bool:
    """Real data behind a password throttle keyed on the client address.

    `shared_gate` and `local_password` count wrong passwords per client
    (`app/accounts/shared_gate.py`, `app/accounts/throttle.py`), and the client is
    `app.core.client_ip.client_ip`. `cloudflare_access` has no password and no
    such throttle; `none` serves no real data (E006).
    """
    from app.accounts.enums import AuthMode

    return bool(settings.REAL_DATA_ALLOWED) and mode in (
        AuthMode.SHARED_GATE,
        AuthMode.LOCAL_PASSWORD,
    )


def _client_address_problems(mode: str) -> list[Error | Warning]:
    """The throttle must see the client, not the tunnel (JRF-02).

    Behind `cloudflared` every request reaches gunicorn from the connector, and
    `CF-Connecting-IP` is believed only with `TRUST_CF_CONNECTING_IP`, which is
    `DJANGO_BEHIND_TLS_PROXY` (JOPS-008). Without it the per-client throttle is
    one bucket for the whole department: five wrong passwords from anybody lock
    everybody out. On real data that is refused rather than warned about, so
    release step 6 (`run --rm web … migration_plan`) stops on it before the
    backup and the swap. Elsewhere `juristid.E014` still warns.

    Real data in the one other mode it may sit behind, `cloudflare_access`, has
    no password throttle to share but needs the same flag for everything else
    it does: `juristid.E022`. Without it Django believes every request arrived
    in clear — no `Strict-Transport-Security` header, `request.is_secure()`
    False, CSRF without its referer check — and every audit row records the
    tunnel's address. Both real-data templates set
    `DJANGO_SECURE_SSL_REDIRECT=0`, so no redirect loop would make the missing
    flag visible, and the README's switch to Cloudflare Access is "set AUTH_MODE
    and restart".
    """
    from app.accounts.enums import AuthMode

    if not _throttle_needs_the_client_address(mode):
        if (
            mode == AuthMode.CLOUDFLARE_ACCESS
            and settings.REAL_DATA_ALLOWED
            and not settings.DEBUG
            and not getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
        ):
            return [
                Error(
                    "Real data is served and nothing tells Django the connection is secure.",
                    hint=(
                        "Set DJANGO_BEHIND_TLS_PROXY=1 (the tunnel is the only way in). "
                        "Without it no HSTS header is sent, request.is_secure() is False, "
                        "CSRF skips its referer check, and audit rows record the tunnel's "
                        "address instead of the client's (app/core/client_ip.py)."
                    ),
                    id="juristid.E022",
                )
            ]
        return []
    if getattr(settings, "TRUST_CF_CONNECTING_IP", False):
        return []
    return [
        Error(
            "Real data behind a password throttle, and the client's address is not trusted "
            "from the proxy.",
            hint=(
                "Set DJANGO_BEHIND_TLS_PROXY=1 (the tunnel is the only way in). Without it "
                "every request arrives from the tunnel's address, the per-client throttle "
                "becomes one bucket for everybody, and a few wrong passwords lock the whole "
                "department out (app/core/client_ip.py)."
            ),
            id="juristid.E020",
        )
    ]


#: OWASP's minimum Argon2id configuration: 19 MiB of memory, two passes.
ARGON2_MINIMUM_MEMORY_KIB = 19456
ARGON2_MINIMUM_TIME_COST = 2


def _local_password_problems() -> list[Error | Warning]:
    """Every safeguard personal sign-in depends on, actually present (docs/adr/0145).

    Two tiers, and the line is the one the rest of this file draws. What makes
    the mode unsafe *anywhere* — a password floor below NIST's, Argon2id not the
    hasher, a limit that is zero — refuses every process. What makes it unsafe
    *for real data* — a test-grade hash cost, no dedicated MFA key, no TLS —
    refuses a deployment marked REAL_DATA_ALLOWED, which is the only kind that
    could hold a real person's password.
    """
    from app.accounts.passwords import MINIMUM_LENGTH

    problems: list[Error | Warning] = []

    if int(getattr(settings, "LOCAL_AUTH_PASSWORD_MIN_LENGTH", 0)) < MINIMUM_LENGTH:
        problems.append(
            Error(
                f"LOCAL_AUTH_PASSWORD_MIN_LENGTH is below {MINIMUM_LENGTH}.",
                hint="NIST SP 800-63B-4 requires 15 characters for a password used on its own.",
                id="juristid.E030",
            )
        )

    first_hasher = (settings.PASSWORD_HASHERS or [""])[0]
    if "Argon2" not in first_hasher:
        problems.append(
            Error(
                "Personal passwords would not be hashed with Argon2id.",
                hint="The first entry of PASSWORD_HASHERS must be an Argon2 hasher.",
                id="juristid.E031",
            )
        )
    elif settings.REAL_DATA_ALLOWED and (
        int(settings.LOCAL_AUTH_ARGON2_MEMORY_KIB) < ARGON2_MINIMUM_MEMORY_KIB
        or int(settings.LOCAL_AUTH_ARGON2_TIME_COST) < ARGON2_MINIMUM_TIME_COST
        or int(settings.LOCAL_AUTH_ARGON2_PARALLELISM) < 1
    ):
        problems.append(
            Error(
                "The Argon2id cost is below OWASP's minimum for a real-data deployment.",
                hint=(
                    f"LOCAL_AUTH_ARGON2_MEMORY_KIB >= {ARGON2_MINIMUM_MEMORY_KIB}, "
                    f"LOCAL_AUTH_ARGON2_TIME_COST >= {ARGON2_MINIMUM_TIME_COST}, "
                    "LOCAL_AUTH_ARGON2_PARALLELISM >= 1."
                ),
                id="juristid.E031",
            )
        )

    limits = {
        "LOCAL_AUTH_SESSION_IDLE_SECONDS": settings.LOCAL_AUTH_SESSION_IDLE_SECONDS,
        "LOCAL_AUTH_SESSION_ABSOLUTE_SECONDS": settings.LOCAL_AUTH_SESSION_ABSOLUTE_SECONDS,
        "LOCAL_AUTH_REAUTH_SECONDS": settings.LOCAL_AUTH_REAUTH_SECONDS,
        "LOCAL_AUTH_ACTIVATION_LINK_SECONDS": settings.LOCAL_AUTH_ACTIVATION_LINK_SECONDS,
        "LOCAL_AUTH_RESET_LINK_SECONDS": settings.LOCAL_AUTH_RESET_LINK_SECONDS,
    }
    unbounded = sorted(name for name, value in limits.items() if int(value) <= 0)
    if unbounded:
        problems.append(
            Error(
                f"Personal sign-in limits that are not positive: {', '.join(unbounded)}.",
                hint="A zero limit is a session, a re-authentication or a link that never ends.",
                id="juristid.E032",
            )
        )

    # The MCP process never reads or writes a second factor, and must not hold
    # the key that decrypts them (juristid.E046).
    if (
        settings.REAL_DATA_ALLOWED
        and not getattr(settings, "LOCAL_AUTH_MFA_ENCRYPTION_KEY", "")
        and not _is_mcp_process()
    ):
        problems.append(
            Error(
                "LOCAL_AUTH_MFA_ENCRYPTION_KEY is empty on a real-data deployment.",
                hint=(
                    "TOTP secrets would be encrypted under a key derived from SECRET_KEY, so "
                    "rotating SECRET_KEY would silently break every enrolled authenticator. Set a "
                    "dedicated host-side secret."
                ),
                id="juristid.E033",
            )
        )

    if not settings.DEBUG and not (
        settings.SESSION_COOKIE_SECURE
        and settings.CSRF_COOKIE_SECURE
        and settings.SESSION_COOKIE_HTTPONLY
    ):
        problems.append(
            Error(
                "Personal sign-in is on with a session or CSRF cookie that is not Secure, or "
                "a session cookie readable by scripts.",
                hint="SESSION_COOKIE_SECURE, CSRF_COOKIE_SECURE and SESSION_COOKIE_HTTPONLY.",
                id="juristid.E034",
            )
        )

    if settings.REAL_DATA_ALLOWED and not (
        getattr(settings, "SECURE_PROXY_SSL_HEADER", None) or settings.SECURE_SSL_REDIRECT
    ):
        problems.append(
            Error(
                "Personal sign-in on a real-data deployment with nothing enforcing HTTPS.",
                hint=(
                    "Set DJANGO_BEHIND_TLS_PROXY=1 behind the tunnel, or "
                    "DJANGO_SECURE_SSL_REDIRECT=1. A password must never cross the network in "
                    "clear."
                ),
                id="juristid.E035",
            )
        )

    breached = getattr(settings, "LOCAL_AUTH_BREACHED_PASSWORDS_PATH", "")
    if breached:
        from pathlib import Path

        if not Path(breached).is_file():
            problems.append(
                Warning(
                    "LOCAL_AUTH_BREACHED_PASSWORDS_PATH does not name a readable file.",
                    hint="The common-password list still applies; the breach list does not.",
                    id="juristid.W032",
                )
            )

    return problems


#: Backends that would write a message — and the one-time link in it — to a
#: console, a file or memory rather than to its recipient.
_NON_DELIVERING_BACKENDS = (
    "django.core.mail.backends.console.EmailBackend",
    "django.core.mail.backends.filebased.EmailBackend",
    "django.core.mail.backends.locmem.EmailBackend",
)


def _account_email_problems(mode: str) -> list[Error | Warning]:
    """Account mail is off unless it was turned on deliberately, in the one mode it belongs to."""
    from app.accounts.enums import AuthMode

    if not getattr(settings, "ACCOUNT_EMAIL_DELIVERY_ENABLED", False):
        return []
    problems: list[Error | Warning] = []
    if mode != AuthMode.LOCAL_PASSWORD:
        problems.append(
            Error(
                "ACCOUNT_EMAIL_DELIVERY_ENABLED is on in a mode that has no account e-mail.",
                hint=(
                    "Invitations and reset links exist only under AUTH_MODE=local_password. "
                    "Turning delivery on is a step of the activation runbook, not a setting to "
                    "leave on beside the shared gate."
                ),
                id="juristid.E036",
            )
        )
    base = getattr(settings, "ACCOUNT_LINK_BASE_URL", "") or ""
    if not base or (settings.REAL_DATA_ALLOWED and not base.startswith("https://")):
        problems.append(
            Error(
                "Account e-mail is on without an https ACCOUNT_LINK_BASE_URL.",
                hint=(
                    "Links are built from this setting, never from the request's Host header, "
                    "and on a real-data deployment it must be the final https address."
                ),
                id="juristid.E037",
            )
        )
    if not getattr(settings, "ACCOUNT_EMAIL_FROM", ""):
        problems.append(
            Error(
                "Account e-mail is on without ACCOUNT_EMAIL_FROM.",
                hint="State the sender address the Chamber's mail service accepts.",
                id="juristid.E037",
            )
        )
    if settings.REAL_DATA_ALLOWED and settings.EMAIL_BACKEND in _NON_DELIVERING_BACKENDS:
        problems.append(
            Error(
                "Account e-mail on a real-data deployment would be written to a console, a "
                "file or memory.",
                hint="The message carries a one-time credential; it may only go to its recipient.",
                id="juristid.E038",
            )
        )
    return problems


#: Long enough that guessing is not the attack. Shorter than this and the
#: throttle is doing all the work, which is not what a throttle is for.
MINIMUM_SHARED_GATE_LENGTH = 12

#: The shortest idle limit the gate can keep: its last-request stamp is written
#: at most this often (`shared_gate.LAST_SEEN_RESOLUTION`, five minutes).
MINIMUM_SHARED_GATE_IDLE_SECONDS = 300


#: The dedicated MFA key's floor beside the shared gate (juristid.E048): the
#: same 32 the MCP authenticator key needs (mcp_access.E004).
MINIMUM_MFA_KEY_LENGTH = 32


def _shared_gate_problems() -> list[Error | Warning]:
    from app.accounts import shared_gate
    from app.accounts.enums import AuthMode

    problems: list[Error | Warning] = []
    password = shared_gate.configured_password()

    if not password:
        problems.append(
            Error(
                "AUTH_MODE is shared_gate but JURISTID_SHARED_GATE_PASSWORD is empty.",
                hint=(
                    "The password is a host-side secret. It belongs in the deployment's "
                    "environment file and nowhere else — not in Git, not in Compose "
                    "defaults, not in the image."
                ),
                id="juristid.E010",
            )
        )
    elif len(password) < MINIMUM_SHARED_GATE_LENGTH:
        problems.append(
            Error(
                f"The shared gate password is shorter than {MINIMUM_SHARED_GATE_LENGTH} "
                "characters.",
                hint=(
                    "This replaced a four-digit PIN that was explicitly not good enough "
                    "for real data. A longer password is the reason the replacement is "
                    "acceptable; rate limiting is defence in depth, not the control."
                ),
                id="juristid.E011",
            )
        )

    if settings.SHARED_GATE_MAX_ATTEMPTS < 1 or settings.SHARED_GATE_LOCKOUT_SECONDS < 1:
        problems.append(
            Error(
                "The shared gate is configured with no working rate limit.",
                hint="SHARED_GATE_MAX_ATTEMPTS and SHARED_GATE_LOCKOUT_SECONDS must be positive.",
                id="juristid.E012",
            )
        )

    # The verified administrator session (docs/adr/0186) seals administrators'
    # TOTP secrets under this key. Without it they fall back to a key derived
    # from SECRET_KEY, and a routine SECRET_KEY rotation would silently leave
    # both administrators unable to step up — the same reason juristid.E033
    # gives under personal sign-in, now true beside the gate too.
    mfa_key = getattr(settings, "LOCAL_AUTH_MFA_ENCRYPTION_KEY", "") or ""
    if settings.REAL_DATA_ALLOWED and len(mfa_key) < MINIMUM_MFA_KEY_LENGTH:
        problems.append(
            Error(
                "LOCAL_AUTH_MFA_ENCRYPTION_KEY is empty or shorter than "
                f"{MINIMUM_MFA_KEY_LENGTH} characters on a real-data shared-gate deployment.",
                hint=(
                    "Administrator authenticators (Haldus → Halduri sisselogimine) would be "
                    "sealed under a key derived from SECRET_KEY, and rotating SECRET_KEY would "
                    "lock both administrators out. Generate a dedicated host-side value in the "
                    "release kit before the swap (`openssl rand -base64 48` into the "
                    "environment file, docs/adr/0186 §7); never reuse DJANGO_SECRET_KEY."
                ),
                id="juristid.E048",
            )
        )

    if settings.SHARED_GATE_IDLE_SECONDS < MINIMUM_SHARED_GATE_IDLE_SECONDS or (
        settings.SHARED_GATE_IDLE_SECONDS > settings.SHARED_GATE_SESSION_SECONDS
    ):
        problems.append(
            Error(
                f"SHARED_GATE_IDLE_SECONDS is outside {MINIMUM_SHARED_GATE_IDLE_SECONDS}–"
                "SHARED_GATE_SESSION_SECONDS.",
                hint=(
                    "The idle clock is stamped at most every five minutes, so a shorter "
                    "limit asks an active reader for the password; a limit beyond the "
                    "absolute one never fires. The decided value is 28800 (8 hours)."
                ),
                id="juristid.E021",
            )
        )

    if (
        not settings.DEBUG
        and not getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
        # On real data the same missing flag is juristid.E020, an error; said once.
        and not (
            _throttle_needs_the_client_address(AuthMode.SHARED_GATE)
            and not getattr(settings, "TRUST_CF_CONNECTING_IP", False)
        )
    ):
        problems.append(
            Warning(
                "The shared gate is on but nothing tells Django the connection is secure.",
                hint=(
                    "Set DJANGO_BEHIND_TLS_PROXY=1 where a proxy terminates TLS. Without "
                    "it no HSTS header is sent, request.is_secure() is False, CSRF "
                    "skips its referer check, and audit rows and the gate throttle see "
                    "the tunnel's address instead of the client's (app/core/client_ip.py)."
                ),
                id="juristid.E014",
            )
        )

    if not settings.DEBUG and not settings.SESSION_COOKIE_SECURE:
        problems.append(
            Error(
                "The shared gate is on with a session cookie that is not Secure.",
                hint="One password guards everything here; its session must not travel in clear.",
                id="juristid.E013",
            )
        )

    return problems


#: The browser's secrets, which the MCP process must not hold (docs/adr/0185 §6):
#: the gate password, the key second factors are encrypted under, and the mail
#: password. By environment variable, so a refusal names the variable and never
#: its value.
MCP_FORBIDDEN_SECRETS = {
    "JURISTID_SHARED_GATE_PASSWORD": "SHARED_GATE_PASSWORD",
    "LOCAL_AUTH_MFA_ENCRYPTION_KEY": "LOCAL_AUTH_MFA_ENCRYPTION_KEY",
    "DJANGO_EMAIL_HOST_PASSWORD": "EMAIL_HOST_PASSWORD",
    # Seals the MCP authenticators; only `web` opens them (MCPSEC-07).
    "MCP_AUTHENTICATOR_KEY": "MCP_AUTHENTICATOR_KEY",
    # Derives a rotated refresh token's successor; only `web` rotates (NEW-01).
    "MCP_TOKEN_DERIVATION_KEY": "MCP_TOKEN_DERIVATION_KEY",
}


def _is_https_url(value: str, *, origin_only: bool) -> bool:
    parts = urlsplit(value or "")
    if parts.scheme != "https" or not parts.hostname:
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    return not (origin_only and parts.path not in ("", "/"))


def _process_role_problems() -> list[Error | Warning]:
    """The process role is one this application has, and the MCP role is configured.

    The MCP process answers an AI client on a colleague's behalf, outside the
    browser, so what it depends on is different and is refused here rather than
    discovered on the first call (docs/adr/0185):

    - E040: a role nobody wrote — a typo would otherwise run as the browser;
    - E041: MCP_ENABLED off — a release carrying the code changes nothing;
    - E042: JURISTID_PUBLIC_ORIGIN, the OAuth issuer and the base of every link
      the tools return, is not one https origin;
    - E043: MCP_RESOURCE_URLS, the audiences a token may carry, is empty or not
      all https;
    - E044: DEBUG, whose error pages would answer a tool's failure with the
      code and the data around it;
    - E045: the database connection would not start read-only;
    - E046: the process holds a browser secret it has no use for.
    """
    role = _process_role()
    if role not in KNOWN_PROCESS_ROLES:
        return [
            Error(
                f"JURISTID_PROCESS_ROLE={role!r} is not a role this application has.",
                hint=(
                    "Leave it empty for the browser application and its workers, or set mcp "
                    "(the MCP server), mcp_writer (the MCP write gateway) or migrate (the "
                    "compose migrate service)."
                ),
                id="juristid.E040",
            )
        ]
    if role == "mcp_writer":
        return _mcp_writer_problems()
    if role != "mcp":
        return _browser_side_write_problems()

    problems: list[Error | Warning] = []
    if not getattr(settings, "MCP_ENABLED", False):
        problems.append(
            Error(
                "The MCP process is starting with MCP_ENABLED off.",
                hint=(
                    "Set MCP_ENABLED=1 in its environment, and on `web` too — or do not start "
                    "the `mcp` service. Off is the default (docs/adr/0185)."
                ),
                id="juristid.E041",
            )
        )
    if not _is_https_url(getattr(settings, "JURISTID_PUBLIC_ORIGIN", ""), origin_only=True):
        problems.append(
            Error(
                "JURISTID_PUBLIC_ORIGIN is not an https origin.",
                hint=(
                    "The OAuth issuer and every link the tools return are built from it, never "
                    "from a request's Host header: e.g. https://juristid.orgusaar.ee, no path."
                ),
                id="juristid.E042",
            )
        )
    resources = list(getattr(settings, "MCP_RESOURCE_URLS", []) or [])
    if not resources or not all(_is_https_url(url, origin_only=False) for url in resources):
        problems.append(
            Error(
                "MCP_RESOURCE_URLS is empty or names a URL that is not https.",
                hint=(
                    "List the MCP endpoint URL(s) a token may be issued for — the Secure MCP "
                    "Tunnel URL and/or the public one — comma-separated, each https."
                ),
                id="juristid.E043",
            )
        )
    if settings.DEBUG:
        problems.append(
            Error(
                "The MCP process is starting with DJANGO_DEBUG on.",
                hint="It answers outside the browser, on a colleague's behalf; never in debug.",
                id="juristid.E044",
            )
        )
    database: dict[str, Any] = settings.DATABASES["default"]
    connection_options = database.get("OPTIONS") or {}
    options = (
        str(connection_options.get("options") or "") if isinstance(connection_options, dict) else ""
    )
    if "default_transaction_read_only=on" not in options.replace(" ", ""):
        problems.append(
            Error(
                "The MCP process's database connection does not start read-only.",
                hint=(
                    "config/settings.py adds `-c default_transaction_read_only=on` in the mcp "
                    "role; something replaced DATABASES['default']['OPTIONS'] after it."
                ),
                id="juristid.E045",
            )
        )
    held = sorted(
        name for name, setting in MCP_FORBIDDEN_SECRETS.items() if getattr(settings, setting, "")
    )
    if held:
        problems.append(
            Error(
                f"The MCP process holds browser secrets it has no use for: {', '.join(held)}.",
                hint=(
                    "Give the `mcp` service its own minimal environment file, not the web's "
                    "(docs/adr/0185 §6)."
                ),
                id="juristid.E046",
            )
        )
    if getattr(settings, "MCP_WRITES_ENABLED", False):
        problems.extend(_gateway_key_problems("The MCP process"))
    if _connects_as_the_writer_role():
        problems.append(
            Error(
                "The MCP process connects to the database as the MCP writer role.",
                hint=(
                    "`mcp` holds only its own SELECT-only role (POSTGRES_USER=juristid_mcp in "
                    "juristid-mcp.env); the writer's credentials belong to juristid-mcp-writer.env "
                    "and the `mcp-writer` service alone (docs/mcp/OPERATIONS.md, Phase 2)."
                ),
                id="juristid.E058",
            )
        )
    return problems


# -- the MCP write gateway (`mcp_writer`, docs/adr/0189) ----------------------------

#: The gateway key's floor: it is the one shared secret between `mcp` and
#: `mcp-writer`, compared in constant time (the helper script generates 64).
MINIMUM_GATEWAY_KEY_LENGTH = 32

#: Everything `MCP_FORBIDDEN_SECRETS` keeps from `mcp`, the write gateway does
#: not hold either: it opens no gate, seals no authenticator, rotates no refresh
#: token and sends no mail. A grant's personal TOTP is checked by `web` on the
#: approval page, never by the gateway.
MCP_WRITER_FORBIDDEN_SECRETS = MCP_FORBIDDEN_SECRETS


def _gateway_key_problems(process: str) -> list[Error | Warning]:
    """juristid.E052: the key `mcp` presents to `mcp-writer` is a real one."""
    key = str(getattr(settings, "MCP_WRITE_GATEWAY_KEY", "") or "")
    weak = (
        len(key) < MINIMUM_GATEWAY_KEY_LENGTH
        or key.strip().lower().startswith(TEMPLATE_PLACEHOLDER_PREFIX)
        or key == settings.SECRET_KEY
    )
    if not weak:
        return []
    return [
        Error(
            f"{process} needs MCP_WRITE_GATEWAY_KEY: at least {MINIMUM_GATEWAY_KEY_LENGTH} "
            "characters, not a placeholder and not DJANGO_SECRET_KEY.",
            hint=(
                "Generate it into juristid-mcp.env and juristid-mcp-writer.env together with "
                "scripts/deploy/juristid-mcp-writer-keys.sh; it never goes into juristid.env."
            ),
            id="juristid.E052",
        )
    ]


def _connects_as_the_writer_role() -> bool:
    from app.mcp_writes.db_role import DEFAULT_ROLE

    user = str(settings.DATABASES["default"].get("USER") or "").strip().lower()
    return user == DEFAULT_ROLE or user.startswith(f"{DEFAULT_ROLE}_")


def _browser_side_write_problems() -> list[Error | Warning]:
    """juristid.E057: `web` and its workers never hold the gateway key.

    The key proves to the write gateway that a request comes from the `mcp`
    container. `web` has no route to the gateway and no reason to call it —
    approval is a row it writes — so holding the key there would only widen who
    could forge that proof. Nor does it connect as the writer role.
    """
    problems: list[Error | Warning] = []
    if str(getattr(settings, "MCP_WRITE_GATEWAY_KEY", "") or ""):
        problems.append(
            Error(
                "The browser application or one of its workers holds MCP_WRITE_GATEWAY_KEY.",
                hint=(
                    "Only `mcp` and `mcp-writer` hold it (juristid-mcp.env and "
                    "juristid-mcp-writer.env). Remove it from juristid.env; `web` needs only "
                    "MCP_WRITES_ENABLED (docs/mcp/OPERATIONS.md, Phase 2)."
                ),
                id="juristid.E057",
            )
        )
    if _connects_as_the_writer_role():
        problems.append(
            Error(
                "The browser application connects to the database as the MCP writer role.",
                hint="`web` and its workers use the owner role of juristid.env.",
                id="juristid.E058",
            )
        )
    return problems


def _mcp_writer_problems() -> list[Error | Warning]:
    """What the MCP write gateway depends on, refused before it listens (docs/adr/0189).

    - E051: MCP_WRITES_ENABLED off — the gateway would refuse every call;
    - E052: no strong MCP_WRITE_GATEWAY_KEY;
    - E053: JURISTID_PUBLIC_ORIGIN, the base of every approval link, is not one
      https origin;
    - E054: MCP_ENABLED off or MCP_RESOURCE_URLS not https — the gateway verifies
      the forwarded bearer token itself, and with either missing it would
      refuse every token;
    - E055: DEBUG;
    - E056: a browser secret it has no use for;
    - E050 (a database check, `check_mcp_writer_database_role`): its role.
    """
    problems: list[Error | Warning] = []
    if not getattr(settings, "MCP_WRITES_ENABLED", False):
        problems.append(
            Error(
                "The MCP write gateway is starting with MCP_WRITES_ENABLED off.",
                hint=(
                    "Set MCP_WRITES_ENABLED=1 in juristid-mcp-writer.env — or stop the "
                    "`mcp-writer` service, which is the kill switch for AI writes. Off is the "
                    "default (docs/adr/0189)."
                ),
                id="juristid.E051",
            )
        )
    problems.extend(_gateway_key_problems("The MCP write gateway"))
    if not _is_https_url(getattr(settings, "JURISTID_PUBLIC_ORIGIN", ""), origin_only=True):
        problems.append(
            Error(
                "JURISTID_PUBLIC_ORIGIN is not an https origin.",
                hint=(
                    "Every approval link the gateway returns is built from it, never from a "
                    "request's Host header: e.g. https://juristid.orgusaar.ee, no path."
                ),
                id="juristid.E053",
            )
        )
    resources = list(getattr(settings, "MCP_RESOURCE_URLS", []) or [])
    if (
        not getattr(settings, "MCP_ENABLED", False)
        or not resources
        or not all(_is_https_url(url, origin_only=False) for url in resources)
    ):
        problems.append(
            Error(
                "The MCP write gateway needs MCP_ENABLED=1 and MCP_RESOURCE_URLS (https).",
                hint=(
                    "It verifies the forwarded bearer token itself, against the same audiences "
                    "as `mcp`: copy both values from juristid-mcp.env."
                ),
                id="juristid.E054",
            )
        )
    if settings.DEBUG:
        problems.append(
            Error(
                "The MCP write gateway is starting with DJANGO_DEBUG on.",
                hint="It changes records on a colleague's behalf; never in debug.",
                id="juristid.E055",
            )
        )
    held = sorted(
        name
        for name, setting in MCP_WRITER_FORBIDDEN_SECRETS.items()
        if getattr(settings, setting, "")
    )
    if held:
        problems.append(
            Error(
                "The MCP write gateway holds browser secrets it has no use for: "
                f"{', '.join(held)}.",
                hint=(
                    "Give `mcp-writer` its own minimal environment file, "
                    "juristid-mcp-writer.env — never juristid.env or juristid-mcp.env."
                ),
                id="juristid.E056",
            )
        )
    return problems


def _names_default(kwargs: dict[str, Any]) -> bool:
    """Whether a database check was asked to look at the ``default`` database."""
    return "default" in (kwargs.get("databases") or ())


@register(Tags.database)
def check_mcp_database_role(app_configs: Any = None, **kwargs: Any) -> list[Error | Warning]:
    """juristid.E047: the MCP process is connected as a SELECT-only role (MCPSEC-03).

    `default_transaction_read_only` (E045) is a session default that any code in
    the process can switch off; the role's privileges are what no code can.
    So in the `mcp` role the connected role must hold no superuser or
    role-creating attribute, belong to no other role, own nothing, hold no
    INSERT/UPDATE/DELETE/TRUNCATE/REFERENCES/TRIGGER or CREATE privilege in
    schema public, read the token tables, not read any of `WITHHELD_TABLES`
    (`django_session` and, since SEC-08, the credential and sign-in tables),
    start read-only, and carry its bounds as role settings — `temp_file_limit`,
    `statement_timeout`, `idle_in_transaction_session_timeout`, read-only by
    default (NEW-02) — read from the catalogue, not from this session's options
    (`app.mcp_server.db_role.privilege_problems`).

    Always an error in this process role, whatever `REAL_DATA_ALLOWED` says
    (audit 2026-10-28 C-04): the role is the only lock on what the MCP process
    can do to the database, and a hand-edited env file that dropped the
    real-data flag must not turn a write-capable reader into a warning. No CI
    job or local workflow runs the `mcp` role against the owner role; one that
    needs a reader makes it with `manage.py mcp_db_role --apply`. A database
    check: `run_mcp_server` runs it before serving (`manage.py check --database
    default` does too). Only the catalogue is read.

    Like every database check, silent when no database is named: a plain
    `manage.py check` passes ``databases=None``, which is Django's way of saying
    "do not touch a database" — the image's static check runs without one.
    Before C-04 that went unnoticed because the result was a warning there.
    """
    if _process_role() != "mcp" or not _names_default(kwargs):
        return []
    from django.db import connection

    from app.mcp_server.db_role import privilege_problems

    try:
        with connection.cursor() as cursor:
            problems = privilege_problems(cursor)
    except Exception as error:  # pragma: no cover - the database is down: E047 cannot tell
        problems = [f"the role's privileges could not be read ({type(error).__name__})"]
    if not problems:
        return []
    return [
        Error(
            "The MCP process's database role is not SELECT-only: " + "; ".join(problems) + ".",
            hint=(
                "Create the role from web with `manage.py mcp_db_role --apply --password-stdin` "
                "and give `mcp` its name and password (POSTGRES_USER=juristid_mcp in "
                "juristid-mcp.env; docs/mcp/OPERATIONS.md)."
            ),
            id="juristid.E047",
        )
    ]


@register(Tags.database)
def check_mcp_writer_database_role(app_configs: Any = None, **kwargs: Any) -> list[Error | Warning]:
    """juristid.E050: the write gateway is connected as the least-privilege writer role.

    In the `mcp_writer` role the connected role must be `juristid_mcp_writer`,
    hold no superuser or role-creating attribute, belong to no other role, own
    nothing, hold no CREATE, TRUNCATE, REFERENCES or TRIGGER privilege, write
    only the tables `app.mcp_writes.db_role.WRITE_ALLOWLIST` names (never an
    account, MCP grant, token or approval table), not read `django_session`,
    and carry its bounds as role settings
    (`app.mcp_writes.db_role.privilege_problems_writer`).

    Always an error in this process role, whatever `REAL_DATA_ALLOWED` says
    (audit 2026-10-28 C-04), for the reason E047 gives. A database check: the
    gateway's commands run it before serving. Only the catalogue is read.
    Silent when no database is named, as E047 is.
    """
    if _process_role() != "mcp_writer" or not _names_default(kwargs):
        return []
    from django.db import connection

    from app.mcp_writes.db_role import DEFAULT_ROLE, privilege_problems_writer

    try:
        with connection.cursor() as cursor:
            problems = privilege_problems_writer(cursor, expected_role=DEFAULT_ROLE)
    except Exception as error:  # pragma: no cover - the database is down: E050 cannot tell
        problems = [f"the role's privileges could not be read ({type(error).__name__})"]
    if not problems:
        return []
    return [
        Error(
            "The MCP write gateway's database role is not the least-privilege writer: "
            + "; ".join(problems)
            + ".",
            hint=(
                "Create the role from web with `manage.py mcp_writer_db_role --apply "
                "--password-stdin` and give `mcp-writer` its name and password "
                "(POSTGRES_USER=juristid_mcp_writer in juristid-mcp-writer.env; "
                "docs/mcp/OPERATIONS.md, Phase 2)."
            ),
            id="juristid.E050",
        )
    ]


def _w059(msg: str, hint: str | None = None, *, always_error: bool = False) -> Error | Warning:
    """juristid.W059, or juristid.E059 once the cutover is enforced.

    A warning until stage 4 of the database-role cutover
    (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md): JURISTID_DB_ROLE_ENFORCE=1 in
    juristid.env then makes it an error, so `web` (whose start runs
    `check --database default`, scripts/serve-after-checks.sh) refuses to serve
    as anything but the designed runtime role. A finding about the migration
    process is an error from the start (``always_error``): that process exists
    only after the split, and a migration that is not exactly the designed one
    must not run.
    """
    if always_error or getattr(settings, "JURISTID_DB_ROLE_ENFORCE", False):
        return Error(msg, hint=hint, id="juristid.E059")
    return Warning(msg, hint=hint, id="juristid.W059")


_SPLIT_HINT = (
    "Split the roles as app/core/db_roles.py describes: a NOLOGIN owner "
    "(juristid_owner) that the objects move to (REASSIGN OWNED BY is refused "
    "for the bootstrap superuser, so `manage.py database_roles "
    "--print-bootstrap-sql --previous-owner <role>` moves them one by one), a "
    "migration login that only SET ROLEs to it, and a runtime login "
    "(juristid_app) with DML only; point POSTGRES_USER and POSTGRES_PASSWORD "
    "in juristid.env at the runtime login (deploy/unraid-main/README.md)."
)


@register(Tags.database)
def check_application_database_role(
    app_configs: Any = None, **kwargs: Any
) -> list[Error | Warning]:
    """juristid.W059/E059: each application process is connected as its designed identity.

    The MCP roles are held to least privilege at start-up (E047, E050). The
    application's own connection — the process that parses every upload and
    every form — was not looked at, and on the production host it is the role
    the `db` service was initialised with, which the official image makes the
    cluster superuser (security review 2026-10-29, D-02). A superuser holds
    `pg_read_server_files`, `COPY … TO PROGRAM` and `ALTER SYSTEM`, so any SQL
    mistake in the request path is one step from the database container's
    shell; a least-privilege owner role keeps it to the application's tables.

    `app.core.db_roles.role_state` classifies the connection (PR #792 review,
    P2-01):

    * **pre-cutover** — the bootstrap superuser, the known state until the
      owner splits the roles: one W059 whose message is the one the release
      kit declares (ops/kit/expected-state);
    * **split** — exactly the runtime: nothing;
    * **drift** — anything else for a runtime process (web, a worker, a
      nightly step): a login or SET ROLE other than `juristid_app`, a missing
      or an extra grant, a dangerous privilege, or POSTGRES_ASSUME_ROLE on a
      process that is not the migration process;
    * **migration** — the `migrate` service (JURISTID_PROCESS_ROLE=migrate,
      set in its own compose `environment:`): exactly `juristid_migrator`
      acting as `juristid_owner`, both in their designed shape; anything else
      is E059 at once.

    Only with REAL_DATA_ALLOWED — the local and CI databases are owned by
    whatever role the developer has — and only in the application processes:
    the MCP processes have their own checks. The catalogue is read, nothing
    else.
    """
    if _is_mcp_process() or not _names_default(kwargs) or not settings.REAL_DATA_ALLOWED:
        return []
    from django.db import connection

    from app.core import db_roles

    assume = str(connection.settings_dict.get("OPTIONS", {}).get("assume_role") or "")
    try:
        with connection.cursor() as cursor:
            state = db_roles.role_state(cursor, process_role=_process_role(), assume_role=assume)
    except Exception as error:  # pragma: no cover - the database is down: W059 cannot tell
        return [
            _w059(
                f"The application's database role could not be read ({type(error).__name__}).",
            )
        ]
    if state.state in (db_roles.STATE_SPLIT, db_roles.STATE_MIGRATION):
        return []
    if state.state == db_roles.STATE_MIGRATION_DRIFT:
        return [
            _w059(
                f"The migration process (login {state.session_user}, acting as "
                f"{state.current_user}) is not the designed migration identity: "
                + "; ".join(state.problems)
                + ".",
                hint="See app/core/db_roles.py (juristid_migrator, juristid_owner) and "
                "deploy/unraid-main/DATABASE-ROLE-CUTOVER.md.",
                always_error=True,
            )
        ]
    if state.state == db_roles.STATE_PRE_CUTOVER:
        # Since TQ-B (r108 review): not only the superuser attributes. A role that
        # merely *owns* the tables — what the old hint led to — can still ALTER,
        # DROP and DISABLE TRIGGER, so ownership and DDL privileges count too.
        # The message's opening words are declared by the release kit: keep them.
        return [
            _w059(
                f"The application is connected to PostgreSQL as role {state.current_user}, "
                "which is not a least-privilege runtime role: "
                + "; ".join(state.problems)
                + ". A SQL mistake in a request would then reach more than the application's "
                "rows: the server's files and shell for a superuser, the schema and the "
                "append-only triggers for an owner.",
                hint=_SPLIT_HINT,
            )
        ]
    return [
        _w059(
            f"The application's database identity has drifted from the role design (login "
            f"{state.session_user}, acting as {state.current_user}): "
            + "; ".join(state.problems)
            + ".",
            hint=(
                "A runtime process (web, the workers, the nightly steps) logs in as "
                "juristid_app, assumes no role and holds exactly the runtime grants; only "
                "the migrate service SET ROLEs. Re-assert the grants with `run --rm migrate "
                "python manage.py database_roles --apply-runtime-grants` and correct "
                "juristid.env (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md)."
            ),
        )
    ]


#: What a test instance must not have on: (setting, what it would do).
_NOT_ON_A_TEST_INSTANCE = (
    ("MCP_ENABLED", "the ChatGPT connector"),
    ("MCP_WRITES_ENABLED", "writes through the ChatGPT connector"),
    ("MCP_ANON_ENABLED", "the connector without sign-in"),
    ("ACCOUNT_EMAIL_DELIVERY_ENABLED", "account e-mail"),
    ("NOTIFICATION_EMAIL_ENABLED", "notification e-mail"),
)


@register()
def check_instance_role(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """juristid.E061, E062: the instance role is a known one, and `test` is not half live.

    A test instance starts with every outside reading off (config/settings.py). The
    settings in `_NOT_ON_A_TEST_INSTANCE` are refused instead: each is off unless somebody
    turned it on, so finding one on means the test copy was given the live instance's
    environment file, and that is worth stopping for (docs/adr/0271).
    """
    role = outbound.instance_role()
    if role in ("", outbound.LIVE):
        return []
    if role not in outbound.ROLES:
        return [
            Error(
                "JURISTID_INSTANCE_ROLE is not a known instance role.",
                hint="Set it to `live`, or to `test` for a copy that must not reach outside.",
                id="juristid.E061",
            )
        ]
    return [
        Error(
            f"{name} is on in a test instance: {what}.",
            hint=(
                "A test instance reaches nobody and nobody reaches it from outside. Remove "
                f"{name} from its environment file; the live file must never be copied there."
            ),
            id="juristid.E062",
        )
        for name, what in _NOT_ON_A_TEST_INSTANCE
        if getattr(settings, name, False)
    ]


@register(Tags.database)
def check_instance_mark(app_configs: Any = None, **kwargs: Any) -> list[Error | Warning]:
    """juristid.E064, W065, E066: the database and the setting agree on which instance this is.

    The error is the forgotten setting: a restored copy that would act as the live instance.
    The warning is the forgotten mark on a test instance (app/core/instance_mark.py). Read
    at every start of `web` (scripts/serve-after-checks.sh) and of the ChatGPT connector.
    A database that does not answer cannot say it, so real data is not served until it does:
    Compose starts the process again.
    """
    if not _names_default(kwargs):
        return []
    from app.core import instance_mark

    try:
        marked = instance_mark.is_marked_test()
    except DatabaseError as error:
        if not settings.REAL_DATA_ALLOWED:
            return []
        return [
            Error(
                f"Whether this database is a test copy could not be read ({type(error).__name__}).",
                hint="The process starts once the database answers.",
                id="juristid.E066",
            )
        ]
    is_test = outbound.instance_role() == outbound.TEST
    if marked and not is_test:
        return [
            Error(
                instance_mark.REFUSAL,
                hint=(
                    "Set JURISTID_INSTANCE_ROLE=test in the environment file. If this is meant "
                    "to be the live instance, it is running on a test server's backup: restore "
                    "a live one (deploy/unraid-main/RECOVERY.md)."
                ),
                id="juristid.E064",
            )
        ]
    if is_test and not marked:
        return [
            Warning(
                "This is a test instance and its database is not marked as a test copy.",
                hint="Run `manage.py instance_mark --set-test` after restoring data into it.",
                id="juristid.W065",
            )
        ]
    return []


@register()
def check_instance_role_is_named(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """juristid.E063: a real-data instance says which one it is (docs/adr/0271 §2).

    An empty role acts as the live instance, so a copy whose environment file lost the line
    would reach outside. Every process asks, not only `web`.
    """
    if not settings.REAL_DATA_ALLOWED or outbound.instance_role():
        return []
    return [
        Error(
            "JURISTID_INSTANCE_ROLE is not set, and this instance holds real data.",
            hint="Set JURISTID_INSTANCE_ROLE=live (or test) in the environment file.",
            id="juristid.E063",
        )
    ]


@register(deploy=True)
def check_deployed_runtime(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """juristid.E067: a deployed stack does not serve with a developer's settings.

    Every deployed service carries `JURISTID_RUNTIME=deployed` (deploy/unraid-main/compose.yml).
    Asked by `check --deploy`, which `web` runs before it serves (scripts/serve-after-checks.sh).
    """
    if os.environ.get(RUNTIME_MARKER, "").strip().lower() != "deployed":
        return []
    from app.accounts import shared_gate
    from app.accounts.enums import AuthMode

    wrong = [
        named
        for named, is_wrong in (
            ("DJANGO_DEBUG is on", settings.DEBUG),
            ("DEV_LOGIN_ENABLED is on", settings.DEV_LOGIN_ENABLED),
            ("AUTH_MODE is not set", shared_gate.current_mode() == AuthMode.NONE),
        )
        if is_wrong
    ]
    if not wrong:
        return []
    return [
        Error(
            f"A deployed stack has a developer's settings: {', '.join(wrong)}.",
            hint=(
                "Start the environment file from deploy/unraid-main/.env.example, not from the "
                ".env.example in the repository's root."
            ),
            id="juristid.E067",
        )
    ]


@register()
def check_mcp_anonymous_configuration(app_configs: Any = None, **kwargs: Any) -> list[Error]:
    """juristid.E060: the anonymous MCP endpoint is configured so that it can hold (audit A-01).

    The same rule `build_app` enforces when the server starts
    (`app.mcp_server.anonymous.check_configuration`): a usable path secret and reader account,
    networks that parse, and no `MCP_ANON_ALLOWED_CIDRS` without `MCP_ANON_TRUSTED_PROXY_CIDRS`
    (behind the OpenAI tunnel an address list would be matched against the tunnel client). As a
    system check it also refuses `manage.py check` in the `mcp` role, so a release kit can run the
    NEW image against the host's environment file before it replaces `mcp` and learn there,
    not from a restart loop, that the file needs changing first. Only when the endpoint is on.
    """
    if _process_role() != "mcp" or not getattr(settings, "MCP_ANON_ENABLED", False):
        return []
    from app.mcp_server.anonymous import AnonymousConfigError, check_configuration

    try:
        check_configuration()
    except AnonymousConfigError as error:
        return [
            Error(
                f"The anonymous MCP endpoint cannot be served as configured: {error}",
                hint="Fix juristid-mcp.env before replacing `mcp` (docs/mcp/OPERATIONS.md).",
                id="juristid.E060",
            )
        ]
    return []

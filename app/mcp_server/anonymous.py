"""The read-only MCP endpoint without sign-in (docs/adr/0253), for the workspace-only ChatGPT app.

Off unless ``MCP_ANON_ENABLED``. It is a second, much smaller MCP server inside the `mcp`
process, mounted at ``/a/<MCP_ANON_PATH_SECRET>/mcp`` and built from the read tools only: the write
tools are never constructed for it, so they are *unknown tools* there, and the process has no
write role in any case. Nothing here touches OAuth, the web login or the authenticated ``/mcp``.

Who a call reads as: one READER account named by ``MCP_ANON_USER_UPN``, loaded again on every
call and refused unless it is active, a READER (never a lawyer, head or administrator) and may
read business content. What it may see is therefore what any connected reader may see.

What stands in the way of a stranger who is not in the workspace: the secret path segment
(unguessable, compared in constant time, anything else is 404), a transport limit per source,
a global tool-call limit, and the call log, which marks every call anonymous.

**The source is the transport peer, not a header (audit A-01, 10.12.2026).** Production reaches
this endpoint through the OpenAI tunnel client (`mcp-tunnel`), not through Cloudflare: the peer
is that container, and a ``CF-Connecting-IP`` header is whatever the request carried. Trusting it
let a caller pick its own rate-limit bucket and pass an address list with a forged value. So the
header is read only from a peer in ``MCP_ANON_TRUSTED_PROXY_CIDRS`` (empty by default: never),
for a deployment that really puts a Cloudflare connector in front. Through the tunnel every
workspace member therefore shares one source and one transport budget
(``MCP_ANON_IP_REQUESTS_PER_10M`` HTTP requests per 10 minutes), next to the overall tool-call
budget; neither is a per-person limit, and the connection identifies no member.

``MCP_ANON_ALLOWED_CIDRS`` only means something behind a trusted proxy. Set without one it would
be matched against the tunnel client's own address, so the server refuses to start rather than
serve a list that silently checks nothing (or everything).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from django.conf import settings
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.types import CallToolResult
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.mcp_server import server as core
from app.mcp_server.instructions import ANONYMOUS_INSTRUCTIONS
from app.mcp_server.read_budget import ReadBudget, refusal_meta, refusal_text
from app.mcp_server.runtime import ReaderRuntime

logger = logging.getLogger(__name__)
call_log = logging.getLogger("app.mcp_server.calls")

PATH_PREFIX = "/a/"
PATH_TEMPLATE = "/a/{secret}/mcp"
MIN_SECRET_CHARS = 32
SERVER_TITLE = "Juristid (read-only)"
ANON_DESCRIPTION = (
    "The Estonian Chamber of Commerce's legal-policy register, read-only, for the chamber's "
    "ChatGPT workspace."
)


#: The answer to a question about «my» work: nobody is signed in, so it is not zero but unknown.
NO_PERSONAL_DESK_TEXT = (
    "This connection has no personal account, so it cannot know who is asking or which matters "
    "are theirs. This does not mean that nothing happened. Ask the user for their name, then call "
    "get_recent_activity with scope department and actor set to that name (what they did), or "
    "list_matters with responsible (the matters they are responsible for). For everybody's "
    "activity use scope department without actor."
)


class AnonymousConfigError(ValueError):
    """The switch is on but the configuration is not safe to serve."""


def is_enabled() -> bool:
    return bool(getattr(settings, "MCP_ANON_ENABLED", False))


def check_configuration() -> None:
    """Refuse to serve a half-configured endpoint: a short secret, or no account to read as."""
    secret = str(getattr(settings, "MCP_ANON_PATH_SECRET", "") or "")
    if len(secret) < MIN_SECRET_CHARS or not secret.isascii() or "/" in secret:
        raise AnonymousConfigError(
            f"MCP_ANON_PATH_SECRET must be at least {MIN_SECRET_CHARS} URL-safe characters."
        )
    if not str(getattr(settings, "MCP_ANON_USER_UPN", "") or "").strip():
        raise AnonymousConfigError("MCP_ANON_USER_UPN names the READER account the reads run as.")
    for network in [
        *_networks("MCP_ANON_ALLOWED_CIDRS"),
        *_networks("MCP_ANON_TRUSTED_PROXY_CIDRS"),
    ]:
        try:
            ipaddress.ip_network(network, strict=False)
        except ValueError as exc:
            raise AnonymousConfigError(f"Not a network: {network!r}.") from exc
    if _networks("MCP_ANON_ALLOWED_CIDRS") and not _networks("MCP_ANON_TRUSTED_PROXY_CIDRS"):
        raise AnonymousConfigError(
            "MCP_ANON_ALLOWED_CIDRS needs MCP_ANON_TRUSTED_PROXY_CIDRS: without a trusted proxy "
            "the source is the tunnel client itself, so an address list cannot hold. Leave it "
            "empty for the OpenAI tunnel (docs/adr/0253)."
        )


def _networks(name: str) -> list[str]:
    return [str(n).strip() for n in getattr(settings, name, ()) or () if str(n).strip()]


def _in(address: str, networks: list[str]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(net, strict=False) for net in networks)


def secret_matches(candidate: str) -> bool:
    expected = str(getattr(settings, "MCP_ANON_PATH_SECRET", "") or "")
    return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def source_address(scope: Scope) -> str:
    """The transport peer; ``CF-Connecting-IP`` only when that peer is a trusted proxy (A-01).

    A header from any other peer is ignored, never an error: the OpenAI tunnel client may pass a
    caller's headers through, and the answer must not depend on them.
    """
    client = scope.get("client")
    peer = str(client[0]) if client else ""
    trusted = _networks("MCP_ANON_TRUSTED_PROXY_CIDRS")
    if trusted and _in(peer, trusted):
        forwarded = (Headers(scope=scope).get("cf-connecting-ip") or "").strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return peer
    return peer


def address_allowed(address: str) -> bool:
    networks = _networks("MCP_ANON_ALLOWED_CIDRS")
    return not networks or _in(address, networks)


def reading_account() -> Any | None:
    """The READER account the reads run as, or None. Called in a worker thread, every call."""
    from app.accounts.enums import UserRole
    from app.accounts.models import User
    from app.core.authorization import acting_role, may_read_business_content

    upn = str(settings.MCP_ANON_USER_UPN or "").strip().lower()
    user = User.objects.filter(upn=upn).first() if upn else None
    if user is None or acting_role(user) != UserRole.READER.value:
        return None
    return user if may_read_business_content(user) else None


#: The limits of the application built last (one per process; a test builds its own).
_current_budgets: AnonymousBudgets | None = None


class AnonymousBudgets:
    """The limits of one application: per transport source (HTTP requests) and overall (tool calls).

    Both are shared. Through the OpenAI tunnel there is one source, so ``per_address`` is one
    budget for the whole workspace, exactly as it was in effect before A-01; only behind a trusted
    proxy does it split by the forwarded address.
    """

    def __init__(self) -> None:
        per_ip = int(settings.MCP_ANON_IP_REQUESTS_PER_10M)
        self.per_address = ReadBudget(per_10m=per_ip, per_day=per_ip * 20)
        self.overall = ReadBudget(
            per_10m=int(settings.MCP_ANON_CALLS_PER_10M),
            per_day=int(settings.MCP_ANON_CALLS_PER_DAY),
        )


async def call_tool(
    spec: Any, runtime: ReaderRuntime, ctx: Context, arguments: Mapping[str, Any]
) -> CallToolResult:
    """`server.call_tool` without a token: read as the READER account, count, log as anonymous."""
    started = time.monotonic()
    request = core._request_of(ctx)
    budgets = _current_budgets
    outcome = "error"
    repeated = False  # a refusal right after another: the first one is in the log
    count: int | None = None
    try:
        if not is_enabled() or budgets is None:
            outcome = "unauthorized"
            return core._error(core.UNAUTHORIZED_TEXT)
        over = budgets.overall.admit("anonymous")
        if over is not None:
            outcome = "rate_limited"
            repeated = not over.first
            return core._error(refusal_text(over), meta=refusal_meta(over))
        if spec.name == "get_recent_activity" and arguments.get("scope") in (None, "mine"):
            # A personal desk read by the shared account is empty, and «nothing happened»
            # would be the wrong answer to «what happened on my topics?».
            outcome = "invalid_argument"
            return core._error(NO_PERSONAL_DESK_TEXT)
        outcome, count, result = await core.run_reader(
            spec,
            runtime,
            reading_account,
            arguments,
            refused=lambda: core._error(core.UNAUTHORIZED_TEXT),
        )
        return result
    except Exception as exc:
        logger.error("MCP anonymous tool %s failed: %s", spec.name, type(exc).__name__)
        outcome = "error"
        return core._error(core.FAILED_TEXT)
    finally:
        if not repeated:
            duration = round((time.monotonic() - started) * 1000)
            core._record_call(request, None, spec.name, outcome, duration, count, arguments, True)
            call_log.info(
                "mcp_tool_call %s",
                json.dumps(
                    {
                        "tool": spec.name,
                        "anonymous": True,
                        "outcome": outcome,
                        "duration_ms": duration,
                        "result_count": count,
                    },
                    sort_keys=True,
                ),
            )


#: Read tools never built for the anonymous endpoint: what colleagues wrote about the
#: application itself (docs/adr/0263) is for a signed-in connection only.
NOT_ANONYMOUS = frozenset({"list_feedback", "get_feedback"})


def build_server(runtime: ReaderRuntime) -> MCPServer:
    """The anonymous server: the read tools only, no token verifier, no authorization settings."""
    tools = [
        core._make_tool(spec, runtime, call_tool, anonymous=True)
        for spec in core.tool_specs()
        if spec.name not in NOT_ANONYMOUS
    ]
    server = core.JuristidMCPServer(
        name=core.SERVER_NAME,
        title=SERVER_TITLE,
        description=ANON_DESCRIPTION,
        instructions=ANONYMOUS_INSTRUCTIONS,
        website_url=settings.JURISTID_PUBLIC_ORIGIN or None,
        version=str(settings.APPLICATION_REVISION),
        tools=tools,
        subscriptions=False,
        juristid_tool_names=frozenset(tool.name for tool in tools),
    )
    core._advertise_tools_only(server)
    core._refuse_resource_and_prompt_reads(server)
    server.middleware.insert(0, core.NoEchoRpcErrors(server))
    return server


class AnonymousGate:
    """The door: the secret in the path, the source address and its rate limit, then the SDK.

    Every refusal before the secret matches is a bare 404, so a wrong path says nothing about
    whether the endpoint exists. After it, an address outside the list is 403 and an address over
    its limit is 429 with ``Retry-After``.
    """

    def __init__(self, app: Any, budgets: AnonymousBudgets) -> None:
        self.app = app
        self.budgets = budgets

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        secret = str((scope.get("path_params") or {}).get("secret", ""))
        if not is_enabled() or not secret_matches(secret):
            await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
            return
        address = source_address(scope)
        if not address_allowed(address):
            await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
            return
        over = self.budgets.per_address.admit(f"ip:{address}")
        if over is not None:
            await JSONResponse(
                {"error": "rate_limited"},
                status_code=429,
                headers={"Retry-After": str(over.retry_after_seconds)},
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)


def mount(
    runtime: ReaderRuntime, *, transport: Any, max_bytes: int, listen_host: str
) -> tuple[list[Route], Any, AnonymousBudgets]:
    """The route, the SDK session manager to run, and the budgets; ([], None, …) when off."""
    global _current_budgets
    budgets = _current_budgets = AnonymousBudgets()
    if not is_enabled():
        return [], None, budgets
    check_configuration()
    logger.info(
        "MCP anonymous endpoint on: shared limits %s requests/10 min per transport source (%s), "
        "%s tool calls/10 min and %s/day overall",
        settings.MCP_ANON_IP_REQUESTS_PER_10M,
        "forwarded address behind a trusted proxy"
        if _networks("MCP_ANON_TRUSTED_PROXY_CIDRS")
        else "the tunnel peer; every workspace member shares it",
        settings.MCP_ANON_CALLS_PER_10M,
        settings.MCP_ANON_CALLS_PER_DAY,
    )
    server = build_server(runtime)
    server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=transport,
        max_request_body_size=max_bytes,
        host=listen_host,
    )
    manager = server.session_manager
    endpoint = AnonymousGate(core.NoEchoErrorsMiddleware(StreamableHTTPASGIApp(manager)), budgets)
    return [Route(PATH_TEMPLATE, endpoint=endpoint, methods=["POST"])], manager, budgets

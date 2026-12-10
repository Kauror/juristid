"""The read-only MCP endpoint without sign-in (docs/adr/0253), for the workspace-only ChatGPT app.

Off unless ``MCP_ANON_ENABLED``. It is a second, much smaller MCP server inside the `mcp`
process, mounted at ``/a/<MCP_ANON_PATH_SECRET>/mcp`` and built from the read tools only: the write
tools are never constructed for it, so they are *unknown tools* there, and the process has no
write role in any case. Nothing here touches OAuth, the web login or the authenticated ``/mcp``.

Who a call reads as: one READER account named by ``MCP_ANON_USER_UPN``, loaded again on every
call and refused unless it is active, a READER (never a lawyer, head or administrator) and may
read business content. What it may see is therefore what any connected reader may see.

What stands in the way of a stranger who is not in the workspace: the secret path segment
(unguessable, compared in constant time, anything else is 404), an optional list of source
networks (``MCP_ANON_ALLOWED_CIDRS``, matched against Cloudflare's ``CF-Connecting-IP``), a
per-address and a global rate limit, and the call log, which marks every call anonymous.
"""

from __future__ import annotations

import hmac
import importlib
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
from mcp.types import CallToolResult, TextContent
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.mcp_server import server as core
from app.mcp_server.instructions import instructions_for
from app.mcp_server.read_budget import ReadBudget, refusal_meta, refusal_text
from app.mcp_server.runtime import CallTimedOut, ReaderRuntime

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
    for network in settings.MCP_ANON_ALLOWED_CIDRS:
        ipaddress.ip_network(str(network).strip(), strict=False)


def secret_matches(candidate: str) -> bool:
    expected = str(getattr(settings, "MCP_ANON_PATH_SECRET", "") or "")
    return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def source_address(scope: Scope) -> str:
    """The caller's address: Cloudflare's header (the tunnel is the only way in), else the peer."""
    headers = Headers(scope=scope)
    forwarded = (headers.get("cf-connecting-ip") or "").strip()
    if forwarded:
        return forwarded
    client = scope.get("client")
    return str(client[0]) if client else ""


def address_allowed(address: str) -> bool:
    networks = [str(n).strip() for n in settings.MCP_ANON_ALLOWED_CIDRS if str(n).strip()]
    if not networks:
        return True
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(net, strict=False) for net in networks)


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
    """The limits of one application: per source address (requests) and overall (tool calls)."""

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
    count: int | None = None
    try:
        if not is_enabled() or budgets is None:
            outcome = "unauthorized"
            return core._error(core.UNAUTHORIZED_TEXT)
        over = budgets.overall.admit("anonymous")
        if over is not None:
            outcome = "rate_limited"
            return core._error(refusal_text(over), meta=refusal_meta(over))
        readers = importlib.import_module(core.READERS_MODULE)

        def read_as_the_reader() -> Any:
            user = reading_account()
            if user is None:
                raise core._NoReader()
            return core.read_labelled(spec, readers, user, arguments)

        try:
            answer = await runtime.run(read_as_the_reader)
        except core._NoReader:
            outcome = "unauthorized"
            return core._error(core.UNAUTHORIZED_TEXT)
        except CallTimedOut as exc:
            outcome = "timeout"
            return core._error(str(exc))
        except readers.NotFound:
            outcome = "not_found"
            return core._error(core.NOT_FOUND_TEXT)
        except readers.InvalidArgument as exc:
            outcome = "invalid_argument"
            return core._error(core._safe_message(exc, core.INVALID_ARGUMENT_TEXT))
        except readers.ReaderError as exc:
            outcome = "reader_error"
            return core._error(core._safe_message(exc, core.FAILED_TEXT))
        if not isinstance(answer, Mapping):
            raise TypeError(f"{spec.name}: the reader answered {type(answer).__name__}")
        structured = spec.project(core._jsonable(dict(answer)))
        count = spec.count(structured)
        outcome = "ok"
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(structured, ensure_ascii=False))],
            structured_content=structured,
        )
    except Exception as exc:
        logger.error("MCP anonymous tool %s failed: %s", spec.name, type(exc).__name__)
        outcome = "error"
        return core._error(core.FAILED_TEXT)
    finally:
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


def build_server(runtime: ReaderRuntime) -> MCPServer:
    """The anonymous server: the read tools only, no token verifier, no authorization settings."""
    tools = [
        core._make_tool(spec, runtime, call_tool, anonymous=True) for spec in core.tool_specs()
    ]
    server = core.JuristidMCPServer(
        name=core.SERVER_NAME,
        title=SERVER_TITLE,
        description=ANON_DESCRIPTION,
        instructions=instructions_for(writes_enabled=False),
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

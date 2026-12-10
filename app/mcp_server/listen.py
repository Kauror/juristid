"""Where the MCP server listens, where its healthcheck asks, and which Host that adds.

Audit A-04 binds `mcp` to one fixed address on `mcp_edge` instead of 0.0.0.0,
the way `mcp-writer` binds to its fixed `mcp_write` address
(`app.mcp_writes.gateway`): `web`, the workers and the Cloudflare `tunnel`,
which share `internal` with it, then cannot open a connection to port 8001 at
all, and neither can `mcp-writer` over `mcp_write`. This module ships first and
changes nothing for today's wildcard bind; the Compose and network change that
uses it is a separate step with a one-time network recreation
(docs/mcp/OPERATIONS.md once it lands).

A specific bind has two consequences, both handled here so they cannot drift:

* the healthcheck (`check_mcp_server`) must ask that address — loopback is no
  longer served — and only a wildcard bind still means "ask loopback";
* the healthcheck's own request names that address as its Host, so the address
  is always an allowed Host, whatever MCP_ALLOWED_HOSTS says. An IP literal is
  no DNS-rebinding risk: rebinding needs a name the attacker controls.
"""

from __future__ import annotations

from django.conf import settings

#: Binds that mean "every interface": the healthcheck then asks loopback.
WILDCARD_LISTEN_HOSTS = frozenset({"", "0.0.0.0", "::"})  # noqa: S104 - names, not a bind
#: Names that need no addition: loopback is in the default list already.
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def listen_host() -> str:
    return str(getattr(settings, "MCP_LISTEN_HOST", "") or "").strip()


def probe_host() -> str:
    """Where the healthcheck asks: the listen address, or loopback for a wildcard bind."""
    host = listen_host()
    return "127.0.0.1" if host in WILDCARD_LISTEN_HOSTS else host


def allowed_hosts() -> list[str]:
    """MCP_ALLOWED_HOSTS, plus the specific listen address (with and without its port)."""
    hosts = [str(host) for host in settings.MCP_ALLOWED_HOSTS]
    host = listen_host()
    if host not in WILDCARD_LISTEN_HOSTS and host not in _LOOPBACK:
        port = int(settings.MCP_LISTEN_PORT)
        for extra in (host, f"{host}:{port}"):
            if extra not in hosts:
                hosts.append(extra)
    return hosts

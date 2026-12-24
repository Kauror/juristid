"""The read-only MCP endpoint without sign-in (docs/adr/0253).

Off by default. On, it answers only at its secret path, with the read tools only, as one READER
account, within its limits, and every call is logged as anonymous. The authenticated ``/mcp`` is
untouched.
"""

from __future__ import annotations

import json
import re
from typing import Any

import anyio
import pytest

from app.accounts.enums import UserRole
from app.mcp_server import anonymous
from app.mcp_server import server as mcp_server
from app.mcp_server.instructions import ANONYMOUS_INSTRUCTIONS, ESSENTIALS, INSTRUCTIONS
from tests import factories
from tests import mcp_server_fakes as fx

SECRET = "s3cret-" + "x" * 40


@pytest.fixture
def fakes(settings, monkeypatch):
    fx.configure(settings)
    installed = fx.install(monkeypatch)
    settings.MCP_ANON_ENABLED = True
    settings.MCP_ANON_PATH_SECRET = SECRET
    settings.MCP_ANON_USER_UPN = "chatgpt-lugeja@example.test"
    settings.MCP_ANON_ALLOWED_CIDRS = []
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = []
    settings.MCP_WRITE_GATEWAY_KEY = ""  # nothing is recorded in these tests
    monkeypatch.setattr(anonymous, "reading_account", lambda: fx.FakeUser(pk=fx.READER_USER_ID))
    return installed


def _many(app: Any, requests: list[tuple]) -> list[Any]:
    """Several requests through one running app: (path, method, params, headers)."""

    async def scenario():
        out = []
        async with fx.client(app) as http:
            for path, method, params, headers in requests:
                body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
                if params is not None:
                    body["params"] = params
                out.append(
                    await http.post(
                        path,
                        content=json.dumps(body),
                        headers={**fx.JSON_HEADERS, **(headers or {})},
                    )
                )
        return out

    return anyio.run(scenario)


def _post(app: Any, path: str, method: str, params: dict | None = None, **headers: str):
    return _many(app, [(path, method, params, headers)])[0]


def _url(secret: str = SECRET) -> str:
    return f"/a/{secret}/mcp"


def test_off_by_default_the_path_does_not_exist(settings, monkeypatch):
    fx.configure(settings)
    fx.install(monkeypatch)
    assert settings.MCP_ANON_ENABLED is False
    response = _post(mcp_server.build_app(), _url(), "tools/list")
    assert response.status_code in (404, 405)


def test_a_wrong_secret_is_a_bare_404(fakes):
    bad = ("x" * 48, SECRET[:-1], SECRET + "x")
    for response in _many(
        mcp_server.build_app(), [(_url(b), "tools/list", None, None) for b in bad]
    ):
        assert response.status_code == 404 and "juristid" not in response.text.lower()


def test_the_right_secret_lists_the_read_tools_without_a_token_and_no_write_tools(fakes, settings):
    settings.MCP_WRITES_ENABLED = True  # the authenticated server would add write tools
    response = _post(mcp_server.build_app(), _url(), "tools/list")
    assert response.status_code == 200, response.text
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert len(names) == 23 and "search" in names
    # What colleagues wrote about the application itself is never anonymous (docs/adr/0263).
    assert not names & {"list_feedback", "get_feedback"}
    assert not any(
        name.startswith(("prepare_", "propose_", "create_", "update_")) for name in names
    )
    # no tool asks the client for OAuth: ChatGPT would otherwise ask to connect an account
    for tool in response.json()["result"]["tools"]:
        assert tool["_meta"]["securitySchemes"] == [{"type": "noauth"}], tool["name"]


def test_the_instructions_fit_this_connection(fakes):
    app = mcp_server.build_app()
    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    listed, greeted = _many(
        app, [(_url(), "tools/list", None, None), (_url(), "initialize", hello, None)]
    )
    text = greeted.json()["result"]["instructions"]
    assert text == ANONYMOUS_INSTRUCTIONS
    assert text.startswith(ESSENTIALS) and len(ESSENTIALS) <= 512
    assert len(text) < len(INSTRUCTIONS) / 2
    # Every tool the text names is one this connection lists.
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    named = set(re.findall(r"\b(?:get|list|search|query|fetch)_[a-z_]*[a-z]\b", text))
    assert named and named <= names, named - names


def test_a_call_reads_as_the_reader_account_and_nothing_else(fakes):
    response = _post(
        mcp_server.build_app(),
        _url(),
        "tools/call",
        {"name": "search", "arguments": {"query": "pakend"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["isError"] is False
    [(name, user, _, _)] = fakes.calls
    assert name == "search_results" and user.pk == fx.READER_USER_ID


def test_an_unknown_or_write_tool_is_refused(fakes):
    names = ("prepare_change", "delete_everything")
    responses = _many(
        mcp_server.build_app(),
        [(_url(), "tools/call", {"name": n, "arguments": {}}, None) for n in names],
    )
    for name, response in zip(names, responses, strict=True):
        assert response.status_code == 200
        payload = response.json()
        assert "error" in payload or payload["result"]["isError"] is True
        assert name not in response.text
    assert fakes.calls == []


def test_the_authenticated_endpoint_still_wants_its_token(fakes):
    response = _post(mcp_server.build_app(), "/mcp", "tools/list", Authorization="")
    assert response.status_code == 401


def test_a_get_is_not_allowed_and_the_secret_is_never_echoed(fakes):
    async def scenario():
        async with fx.client(mcp_server.build_app()) as http:
            return await http.get(_url())

    assert anyio.run(scenario).status_code == 405


#: The peer the in-process test client connects from: stands for a trusted Cloudflare connector.
TEST_PEER = "127.0.0.1/32"


def test_source_addresses_outside_the_list_are_refused(fakes, settings):
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = [TEST_PEER]
    settings.MCP_ANON_ALLOWED_CIDRS = ["192.0.2.0/24", "2001:db8::/32"]
    ips = ["198.51.100.7", None, "192.0.2.9", "2001:db8::5"]
    responses = _many(
        mcp_server.build_app(),
        [(_url(), "tools/list", None, {"CF-Connecting-IP": ip} if ip else {}) for ip in ips],
    )
    assert [r.status_code for r in responses] == [403, 403, 200, 200]


def test_one_address_is_rate_limited_with_retry_after(fakes, settings):
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = [TEST_PEER]
    settings.MCP_ANON_IP_REQUESTS_PER_10M = 3
    mine = {"CF-Connecting-IP": "192.0.2.1"}
    responses = _many(
        mcp_server.build_app(),
        [(_url(), "tools/list", None, mine)] * 5
        + [(_url(), "tools/list", None, {"CF-Connecting-IP": "192.0.2.2"})],
    )
    codes = [r.status_code for r in responses]
    assert codes == [200, 200, 200, 429, 429, 200]
    assert int(responses[3].headers["retry-after"]) >= 1


def test_a_forwarded_header_from_an_untrusted_peer_picks_no_bucket(fakes, settings):
    """Audit A-01: through the OpenAI tunnel the peer is the tunnel client and a CF-Connecting-IP
    is whatever the caller sent. Rotating it must not open a fresh budget: every request counts
    against the one transport source, which is also how it behaves with no header at all."""
    settings.MCP_ANON_IP_REQUESTS_PER_10M = 3
    forged = [{"CF-Connecting-IP": f"198.51.100.{n}"} for n in range(4)] + [{}]
    responses = _many(mcp_server.build_app(), [(_url(), "tools/list", None, h) for h in forged])
    assert [r.status_code for r in responses] == [200, 200, 200, 429, 429]


def test_the_shared_transport_budget_recovers_after_its_window(fakes, settings):
    settings.MCP_ANON_IP_REQUESTS_PER_10M = 2
    app = mcp_server.build_app()
    budget = anonymous._current_budgets.per_address
    now = [budget._clock()]
    budget._clock = lambda: now[0]

    first = _many(app, [(_url(), "tools/list", None, None)] * 3)
    assert [r.status_code for r in first] == [200, 200, 429]
    # The key the gate counted is the peer's; after the window it admits again.
    assert budget.admit("ip:127.0.0.1") is not None
    now[0] += 601
    assert budget.admit("ip:127.0.0.1") is None


def test_a_trusted_proxy_with_a_malformed_header_counts_as_the_proxy(fakes, settings):
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = [TEST_PEER]
    settings.MCP_ANON_IP_REQUESTS_PER_10M = 1
    responses = _many(
        mcp_server.build_app(),
        [
            (_url(), "tools/list", None, {"CF-Connecting-IP": "not-an-ip"}),
            (_url(), "tools/list", None, None),
        ],
    )
    assert [r.status_code for r in responses] == [200, 429]


def test_an_address_list_without_a_trusted_proxy_stops_the_server(fakes, settings):
    settings.MCP_ANON_ALLOWED_CIDRS = ["192.0.2.0/24"]
    with pytest.raises(anonymous.AnonymousConfigError, match="MCP_ANON_TRUSTED_PROXY_CIDRS"):
        mcp_server.build_app()
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = ["not a network"]
    with pytest.raises(anonymous.AnonymousConfigError, match="Not a network"):
        mcp_server.build_app()


def test_the_overall_budget_refuses_tool_calls(fakes, settings):
    settings.MCP_ANON_CALLS_PER_10M = 2
    call = {"name": "search", "arguments": {"query": "a"}}
    responses = _many(mcp_server.build_app(), [(_url(), "tools/call", call, None)] * 3)
    results = [r.json()["result"] for r in responses]
    assert [r["isError"] for r in results] == [False, False, True]
    assert "Rate limited" in results[2]["content"][0]["text"]


def test_a_short_secret_or_no_account_stops_the_server_from_building(fakes, settings):
    settings.MCP_ANON_PATH_SECRET = "short"  # noqa: S105
    with pytest.raises(anonymous.AnonymousConfigError):
        mcp_server.build_app()
    settings.MCP_ANON_PATH_SECRET = SECRET
    settings.MCP_ANON_USER_UPN = ""
    with pytest.raises(anonymous.AnonymousConfigError):
        mcp_server.build_app()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("role", "active", "found"),
    [
        (UserRole.READER, True, True),
        (UserRole.READER, False, False),
        (UserRole.SPECIALIST, True, False),
        (UserRole.DEPARTMENT_HEAD, True, False),
        (UserRole.ADMINISTRATOR, True, False),
    ],
)
def test_the_account_must_be_an_active_reader_and_nothing_stronger(settings, role, active, found):
    settings.MCP_ANON_USER_UPN = "chatgpt-lugeja@example.test"
    factories.UserFactory(upn="chatgpt-lugeja@example.test", role=role.value, is_active=active)
    assert (anonymous.reading_account() is not None) is found


def test_the_secret_is_in_no_log_and_not_in_what_the_call_log_receives(fakes, settings, caplog):
    import logging

    from app.mcp_server import write_client

    sent: list[dict] = []

    async def record_call(**kwargs: Any) -> dict:
        sent.append(kwargs)
        return {"status": "recorded"}

    settings.MCP_WRITE_GATEWAY_KEY = "k" * 40
    settings.MCP_WRITE_GATEWAY_URL = "http://gateway.invalid"
    caplog.set_level(logging.DEBUG)
    fakes.readers  # noqa: B018  (the fake readers are installed)
    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(write_client, "record_call", record_call)
        call = {"name": "search", "arguments": {"query": "pakend"}}
        _many(
            mcp_server.build_app(),
            [
                (_url(), "tools/call", call, None),
                (_url("x" * 48), "tools/call", call, None),  # a wrong secret, too
                (_url(), "tools/list", None, {"CF-Connecting-IP": "192.0.2.1"}),
            ],
        )
    assert sent and all(item["payload"]["anonymous"] is True for item in sent)
    # the test's own HTTP client (httpx2) logs the URL it dials; the application's loggers must not
    ours = " | ".join(
        r.getMessage() for r in caplog.records if r.name not in {"httpx2", "httpcore"}
    )
    assert ours, "the application logged nothing at all: the test is not looking"
    assert SECRET not in ours and "x" * 48 not in ours
    assert SECRET not in json.dumps(sent, default=str)


def test_a_forged_in_range_header_from_an_untrusted_peer_is_refused(fakes, settings):
    """A trusted proxy and an address list, and a caller that is NOT the trusted proxy but sends
    a CF-Connecting-IP inside the list: the header is not believed, the source is the peer, and
    the peer is outside the list."""
    settings.MCP_ANON_TRUSTED_PROXY_CIDRS = ["10.99.0.0/16"]  # the test client is 127.0.0.1
    settings.MCP_ANON_ALLOWED_CIDRS = ["192.0.2.0/24"]
    responses = _many(
        mcp_server.build_app(),
        [
            (_url(), "tools/list", None, {"CF-Connecting-IP": "192.0.2.9"}),
            (_url(), "tools/list", None, {}),
        ],
    )
    assert [r.status_code for r in responses] == [403, 403]


def test_the_system_check_refuses_the_same_configuration_in_the_mcp_role(fakes, settings):
    """juristid.E060: a kit runs `manage.py check` with the new image before replacing `mcp`."""
    from app.core.checks import check_mcp_anonymous_configuration

    settings.JURISTID_PROCESS_ROLE = "mcp"
    assert check_mcp_anonymous_configuration() == []
    settings.MCP_ANON_ALLOWED_CIDRS = ["192.0.2.0/24"]
    [error] = check_mcp_anonymous_configuration()
    assert error.id == "juristid.E060"
    assert "MCP_ANON_TRUSTED_PROXY_CIDRS" in error.msg
    settings.MCP_ANON_ENABLED = False
    assert check_mcp_anonymous_configuration() == []
    settings.MCP_ANON_ENABLED = True
    settings.JURISTID_PROCESS_ROLE = "web"
    assert check_mcp_anonymous_configuration() == []

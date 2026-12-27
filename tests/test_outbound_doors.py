"""A test instance reaches nobody (docs/adr/0271).

Two halves. The first reads the whole application for code that can open a connection:
a file the list below does not know fails, so a new way out has to be looked at. The
second turns every switch on, marks the instance as a test one and shows that each way
out still opens nothing.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core import outbound
from app.core.checks import check_instance_role, check_instance_role_is_named

ROOT = Path(__file__).resolve().parents[1]

#: Modules that open connections, by the name an import statement gives.
NETWORK_MODULES = (
    "aiohttp",
    "anthropic",
    "asyncpg",
    "boto3",
    "django.core.mail",
    "ftplib",
    "http.client",
    "httpx",
    "httpx2",
    "imaplib",
    "jwt.PyJWKClient",
    "openai",
    "paramiko",
    "poplib",
    "pywebpush",
    "requests",
    "smtplib",
    "socket",
    "telnetlib",
    "urllib.request",
    "urllib3",
    "websockets",
)

#: Every file that may open a connection to the outside, each asking `app.core.outbound` first.
DOORS = {
    "app/accounts/mail.py",
    "app/legacy_import/lovable_source.py",
    "app/matters/limesurvey.py",
    "app/matters/publication_title.py",
    "app/register_watch/ai_call.py",
    "app/register_watch/sources/http.py",
    "app/stats_chat/loop.py",
}

#: Files that open a connection which is not a way out, and why.
NOT_A_WAY_OUT = {
    "app/accounts/cloudflare_access.py": "sign-in: the identity provider's public keys",
    "app/documents/extraction/isolation.py": "Unix socket to the sealed parser",
    "app/documents/extraction/isolation_child.py": "proves the sealed parser has no network",
    "app/documents/extraction/isolation_server.py": "Unix socket of the sealed parser",
    "app/documents/processing_health.py": "Unix socket to the sealed parser",
    "app/documents/scanner_backends.py": "the virus scanner, on a network that ends at the host",
    "app/mcp_access/oauth.py": "sign-in: the ChatGPT client's public keys; refused with the "
    "connector on a test instance (juristid.E062)",
    "app/mcp_access/services.py": "this machine's own name, for the audit line; connects nowhere",
    "app/mcp_server/management/commands/check_mcp_server.py": "this container's own port",
    "app/mcp_server/write_client.py": "the write gateway on the stack's own network",
    "app/mcp_writes/management/commands/check_mcp_write_gateway.py": "the gateway's own port",
}


def _network_imports(source: str) -> set[str]:
    named: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            named.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            named.add(node.module)
            named.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            # importlib.import_module("…") and __import__("…")
            called = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if called in ("import_module", "__import__"):
                named.add(str(node.args[0].value))
        elif isinstance(node, ast.Attribute) and node.attr == "PyJWKClient":
            # `jwt` is imported whole and connects only through this one of its names.
            named.add("jwt.PyJWKClient")
    return {
        module
        for module in NETWORK_MODULES
        if any(name == module or name.startswith(module + ".") for name in named)
    }


def _files_that_connect() -> dict[str, set[str]]:
    found = {}
    for path in sorted([*(ROOT / "app").rglob("*.py"), *(ROOT / "config").rglob("*.py")]):
        modules = _network_imports(path.read_text(encoding="utf-8"))
        if modules:
            found[path.relative_to(ROOT).as_posix()] = modules
    return found


def test_every_file_that_can_open_a_connection_is_known() -> None:
    found = set(_files_that_connect())
    unknown = found - DOORS - set(NOT_A_WAY_OUT)
    assert not unknown, (
        f"{sorted(unknown)} can open a connection. If it reaches outside, ask app.core.outbound "
        "right before connecting and add it to DOORS; otherwise say why in NOT_A_WAY_OUT."
    )
    assert not (DOORS | set(NOT_A_WAY_OUT)) - found, "a listed file no longer connects"


@pytest.mark.parametrize("path", sorted(DOORS))
def test_every_way_out_asks_first(path: str) -> None:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    asked = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "outbound"
    }
    assert asked & {"is_closed", "require_open"}


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.request",
        "from urllib import request",
        "from urllib.request import urlopen",
        "def f():\n    import httpx",
        "import importlib\nimportlib.import_module('requests')",
    ],
)
def test_the_reading_sees_each_way_of_importing(source: str) -> None:
    assert _network_imports(source)


# -- the role ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "closed"),
    [("", False), ("live", False), ("LIVE ", False), ("test", True), ("tset", True)],
)
def test_only_the_live_role_or_none_is_open(settings, role, closed) -> None:
    settings.JURISTID_INSTANCE_ROLE = role
    assert outbound.is_closed() is closed


def test_a_mistyped_role_is_refused(settings) -> None:
    settings.JURISTID_INSTANCE_ROLE = "tset"
    assert [p.id for p in check_instance_role()] == ["juristid.E061"]


@pytest.mark.parametrize(
    "name",
    [
        "MCP_ENABLED",
        "MCP_WRITES_ENABLED",
        "MCP_ANON_ENABLED",
        "ACCOUNT_EMAIL_DELIVERY_ENABLED",
        "NOTIFICATION_EMAIL_ENABLED",
    ],
)
def test_a_test_instance_with_the_live_file_is_refused(settings, name) -> None:
    setattr(settings, name, True)
    settings.JURISTID_INSTANCE_ROLE = "test"
    assert [p.id for p in check_instance_role()] == ["juristid.E062"]
    settings.JURISTID_INSTANCE_ROLE = "live"
    assert check_instance_role() == []


def test_a_real_data_instance_without_a_role_is_refused(settings) -> None:
    settings.JURISTID_INSTANCE_ROLE = ""
    settings.REAL_DATA_ALLOWED = True
    assert [p.id for p in check_instance_role_is_named()] == ["juristid.E063"]
    settings.JURISTID_INSTANCE_ROLE = "live"
    assert check_instance_role_is_named() == []


# -- settings ----------------------------------------------------------------------------

SWITCHES = {
    "JURISTID_PUBLICATION_TITLE_FETCH": "PUBLICATION_TITLE_FETCH",
    "JURISTID_KODA_NEWS_CHECK": "KODA_NEWS_CHECK",
    "JURISTID_REGISTER_WATCH_FETCH": "REGISTER_WATCH_FETCH",
    "JURISTID_REGISTER_WATCH_AI": "REGISTER_WATCH_AI",
    "JURISTID_REGISTER_AUTO_LINKS": "REGISTER_AUTO_LINKS",
    "JURISTID_REGISTER_AGENDA_AUTO_ADD": "REGISTER_AGENDA_AUTO_ADD",
    "JURISTID_REGISTER_SWEEP": "REGISTER_SWEEP",
    "JURISTID_REGISTER_SWEEP_AI": "REGISTER_SWEEP_AI",
    "JURISTID_RIIGIKOGU_MONITORING": "RIIGIKOGU_MONITORING",
    "JURISTID_RIIGIKOGU_DOCUMENT_AI": "RIIGIKOGU_DOCUMENT_AI",
    "JURISTID_AI_FX_FETCH": "AI_FX_FETCH",
    "JURISTID_LIMESURVEY_USER": "LIMESURVEY_USER",
    "JURISTID_LIMESURVEY_PASSWORD": "LIMESURVEY_PASSWORD",
    "JURISTID_STATS_CHAT": "STATS_CHAT_ENABLED",
    "JURISTID_LOVABLE_SYNC": "LOVABLE_SYNC_ENABLED",
    "JURISTID_LOVABLE_AUDIT": "LOVABLE_AUDIT_ENABLED",
}


@pytest.mark.parametrize("role", ["live", "test", "tset"])
def test_the_role_wins_over_every_switch(role: str) -> None:
    """The settings file itself, in a process of its own, with everything switched on."""
    program = (
        "from config import settings as s\n"
        f"print([n for n in {sorted(SWITCHES.values())!r} if getattr(s, n)])\n"
        "print(s.EMAIL_BACKEND)"
    )
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
        [sys.executable, "-c", program],
        cwd=ROOT,
        env={
            **os.environ,
            **dict.fromkeys(SWITCHES, "1"),
            "DJANGO_DEBUG": "1",
            "DJANGO_EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "JURISTID_INSTANCE_ROLE": role,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    on, backend = done.stdout.strip().splitlines()[-2:]
    if role == "live":
        assert on == repr(sorted(SWITCHES.values()))
        assert backend.endswith("smtp.EmailBackend")
    else:
        assert on == "[]"
        assert backend == "app.accounts.mail.DeliveryDisabledBackend"


# -- each way out, with its own switch forced on ---------------------------------------------


@pytest.fixture
def test_instance(settings, monkeypatch):
    """A test instance with its switches turned on again, and a network that must stay idle."""
    import socket

    settings.JURISTID_INSTANCE_ROLE = "test"
    settings.PUBLICATION_TITLE_FETCH = True
    settings.REGISTER_WATCH_FETCH = True
    settings.LIMESURVEY_USER = "x"
    settings.LIMESURVEY_PASSWORD = "x"  # noqa: S105 - not a password
    settings.ACCOUNT_EMAIL_DELIVERY_ENABLED = True
    settings.NOTIFICATION_EMAIL_ENABLED = True
    settings.AUTH_MODE = "local_password"

    def refuse(*args, **kwargs):
        pytest.fail("a test instance opened a connection")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    return settings


def test_registers_and_the_exchange_rate_are_not_read(test_instance) -> None:
    from app.ai_usage import ecb
    from app.register_watch.sources import http

    host = sorted(http.ALLOWED_HOSTS)[0]
    for read in (
        lambda: http.get_json(host, "/x"),
        lambda: http.get_text(host, "/x"),
        lambda: http.get_bytes(host, "/x"),
        lambda: http.post_form(host, "/x", {}),
        lambda: http.post_json(host, "/x", {}),
    ):
        with pytest.raises(http.FetchError, match="välja lülitatud"):
            read()
    with pytest.raises(ecb.SourceError):
        ecb._https_get(ecb.DAILY_URL, 1024)


def test_lovable_is_not_read(test_instance) -> None:
    from app.legacy_import import lovable_source

    transport = lovable_source.HttpTransport.__new__(lovable_source.HttpTransport)
    with pytest.raises(lovable_source.SourceError) as refused:
        transport._request("GET", "/rest/v1/x", headers={})
    assert refused.value.code == "NOT_LIVE_INSTANCE"


def test_limesurvey_and_koda_ee_are_not_read(test_instance) -> None:
    from app.matters import limesurvey, publication_title

    with pytest.raises(limesurvey.SurveyError):
        limesurvey.fetch("koda.limesurvey.net", 123456)
    assert publication_title.fetch_publication_title("https://www.koda.ee/et/uudised/x") == ""
    assert publication_title.read_koda_page("https://www.koda.ee/sitemap.xml") == ""


def test_no_model_is_asked(test_instance) -> None:
    from app.register_watch import ai_call

    # «Küsi andmetelt» has a client of its own: tests/test_stats_chat_instance_role.py.
    with pytest.raises(outbound.OutboundClosed):
        ai_call.make_client(1.0)


def test_no_email_leaves(test_instance) -> None:
    from app.accounts import mail
    from app.notifications import email

    assert mail.delivery_enabled() is False
    assert email.email_delivery_allowed() is False
    test_instance.JURISTID_INSTANCE_ROLE = "live"
    assert mail.delivery_enabled() is True
    assert email.email_delivery_allowed() is True

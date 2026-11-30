"""The CSRF cookie is not script's to read (audit r99 SEC-13).

No script in this application reads the CSRF cookie: every form carries the
token as a hidden field, and the scripts that post by hand read it from there
(static/js/disclosures.js, app.js, ux.js). So the cookie can be `HttpOnly`, and
an injected script — none is known; the CSP is strict — gets nothing from
`document.cookie`.

The deployed values are read from a child process on the production settings
module, the way `manage.py check` sees them, because the suite's own settings
switch `Secure` off to run over plain HTTP (config/test_settings.py).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from django.urls import reverse

from tests.gate import PASSWORD as GATE_PASSWORD
from tests.gate import apply_shared_gate

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (ROOT / "static" / "js").glob("*.js")

_PRODUCTION_COOKIES = """
import json
from django.conf import settings
print(json.dumps({
    name: getattr(settings, name)
    for name in (
        "DEBUG",
        "SESSION_COOKIE_NAME", "SESSION_COOKIE_SECURE", "SESSION_COOKIE_HTTPONLY",
        "SESSION_COOKIE_SAMESITE", "SESSION_COOKIE_DOMAIN", "SESSION_COOKIE_PATH",
        "CSRF_COOKIE_NAME", "CSRF_COOKIE_SECURE", "CSRF_COOKIE_HTTPONLY",
        "CSRF_COOKIE_SAMESITE", "CSRF_COOKIE_DOMAIN", "CSRF_COOKIE_PATH",
        "SECURE_PROXY_SSL_HEADER",
    )
}))
"""


def production_cookie_settings(**environment: str) -> dict[str, object]:
    """The cookie settings `config.settings` gives a deployment's environment."""
    inherited = {
        name: os.environ[name]
        for name in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")
        if name in os.environ
    }
    result = subprocess.run(  # noqa: S603 - this interpreter and the repository's settings
        [
            sys.executable,
            "-c",
            "import django\ndjango.setup()\n" + _PRODUCTION_COOKIES,
        ],
        cwd=ROOT,
        env={
            **inherited,
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DJANGO_SECRET_KEY": "x" * 64,
            "DJANGO_ALLOWED_HOSTS": "juristid.example",
            **environment,
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_no_script_reads_the_csrf_cookie():
    """What makes `HttpOnly` safe: the token comes from the page, never the cookie."""
    readers = [
        path.name
        for path in SCRIPTS
        if re.search(r"document\.cookie|csrftoken", path.read_text(encoding="utf-8"))
    ]
    assert readers == []


@pytest.mark.django_db
def test_the_csrf_cookie_is_set_http_only(client, settings):
    apply_shared_gate(settings)

    response = client.get(reverse("accounts:shared_gate"))

    assert response.status_code == 200
    assert 'name="csrfmiddlewaretoken"' in response.content.decode()
    morsel = response.cookies[settings.CSRF_COOKIE_NAME]
    assert morsel["httponly"]
    assert morsel["samesite"] == "Lax"


def test_a_deployment_sends_both_cookies_secure_http_only_and_lax():
    deployed = production_cookie_settings(DJANGO_DEBUG="0", DJANGO_BEHIND_TLS_PROXY="1")

    assert deployed["DEBUG"] is False
    assert deployed["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    for cookie in ("SESSION", "CSRF"):
        assert deployed[f"{cookie}_COOKIE_SECURE"] is True, cookie
        assert deployed[f"{cookie}_COOKIE_HTTPONLY"] is True, cookie
        assert deployed[f"{cookie}_COOKIE_SAMESITE"] == "Lax", cookie


def test_a_deployment_names_both_cookies_host_only():
    """`__Host-`: Secure, `Path=/`, no `Domain` — or the browser drops the cookie."""
    deployed = production_cookie_settings(DJANGO_DEBUG="0", DJANGO_BEHIND_TLS_PROXY="1")

    assert deployed["SESSION_COOKIE_NAME"] == "__Host-sessionid"
    assert deployed["CSRF_COOKIE_NAME"] == "__Host-csrftoken"
    for cookie in ("SESSION", "CSRF"):
        assert deployed[f"{cookie}_COOKIE_SECURE"] is True, cookie
        assert deployed[f"{cookie}_COOKIE_PATH"] == "/", cookie
        assert deployed[f"{cookie}_COOKIE_DOMAIN"] is None, cookie


def test_a_development_server_keeps_the_plain_names():
    """Over plain HTTP the cookies are not Secure, and a `__Host-` name would be refused."""
    development = production_cookie_settings(DJANGO_DEBUG="1")

    assert development["SESSION_COOKIE_SECURE"] is False
    assert development["SESSION_COOKIE_NAME"] == "sessionid"
    assert development["CSRF_COOKIE_NAME"] == "csrftoken"


@pytest.mark.django_db
def test_the_host_prefixed_cookies_are_sent_with_what_the_prefix_requires(client, settings):
    """What a browser checks before it keeps a `__Host-` cookie, on a real response."""
    apply_shared_gate(settings)
    settings.SESSION_COOKIE_SECURE = True
    settings.CSRF_COOKIE_SECURE = True
    settings.SESSION_COOKIE_NAME = "__Host-sessionid"
    settings.CSRF_COOKIE_NAME = "__Host-csrftoken"

    client.get(reverse("accounts:shared_gate"), secure=True)
    passed = client.post(reverse("accounts:shared_gate"), {"password": GATE_PASSWORD}, secure=True)

    assert passed.status_code == 302
    for name in ("__Host-sessionid", "__Host-csrftoken"):
        morsel = client.cookies[name]
        assert morsel["secure"], name
        assert morsel["path"] == "/", name
        assert not morsel["domain"], name
    assert "sessionid" not in client.cookies

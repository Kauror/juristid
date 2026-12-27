"""Settings for the test suite.

Tests must behave identically wherever they run, so this module states the
values it depends on explicitly rather than inheriting whatever the surrounding
environment happens to export. It is the module `pytest` is configured to use.

Never point a running process at it.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from config.test_safety import (
    assert_environment_is_safe_for_tests,
    assert_storage_is_isolated,
)

# First, before anything else in this module and before the real settings module
# is imported: refuse to be the test settings of a process that was started in a
# deployment's environment. It is checked here rather than in a system check
# because a check runs after settings are in force, and "in force" is already
# late enough for a test to have written a file (2026-08-24).
assert_environment_is_safe_for_tests()

# Must be set before the real settings module is imported: it refuses to load
# without a secret key, which is the runtime behaviour we want to keep.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key-not-used-anywhere-else")

# What this shell happens to export must not decide what the suite tests: every
# variable the real settings read is hidden while they load, so they take their
# defaults. Kept are the ones that say which database, which process and which
# key this is, and how loud the log is. The environment is put back afterwards,
# because tests start children on the real settings that read it.
_KEPT = re.compile(
    r"POSTGRES_\w+|DATABASE_URL|DJANGO_SECRET_KEY|DJANGO_LOG_LEVEL"
    r"|JURISTID_PROCESS_ROLE|JURISTID_DB_ROLE_ENFORCE"
)
_hidden = {
    name: os.environ.pop(name)
    for name in re.findall(
        r"\benv(?:_\w+)?\(\s*\"([A-Z0-9_]+)\"",
        (Path(__file__).parent / "settings.py").read_text(encoding="utf-8"),
    )
    if name in os.environ and not _KEPT.fullmatch(name)
}
try:
    from config.settings import *
finally:
    os.environ.update(_hidden)

#: Something the running process can be asked, rather than a module name that
#: has to be spelled right. The repository-root `conftest.py` reads it to prove
#: the settings actually in force are these ones.
IS_TEST_SETTINGS = True

# Parsers run in this process for the suite, so a test that swaps a parser for
# a fake one sees the fake run; tests/test_parser_isolation.py switches the
# boundary on where the boundary is what is being tested (docs/adr/0230).
DOCUMENT_PARSER_ISOLATION = "inprocess"

DEBUG = False
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
# Follow `Secure` as config/settings.py does: a `__Host-` name without Secure is
# a cookie a browser refuses. The deployed names are asserted from a child
# process on the real settings (tests/test_cookie_hardening.py).
SESSION_COOKIE_NAME = "sessionid"
CSRF_COOKIE_NAME = "csrftoken"

# The suite models the deployed arrangement, behind the tunnel: `CF-Connecting-IP`
# names the client (app/core/client_ip.py). Stated rather than inherited from
# whether this shell exports DJANGO_BEHIND_TLS_PROXY, and switched off through
# the `settings` fixture by the tests about what happens without a proxy
# (tests/test_client_ip.py).
TRUST_CF_CONNECTING_IP = True

# The environment gates are exercised through the `settings` fixture, so the
# suite starts from the safe position.
DEV_LOGIN_ENABLED = False
REAL_DATA_ALLOWED = False
# Follows REAL_DATA_ALLOWED in config/settings.py; the tests' stores are temporary
# directories, so the import storage tests turn it on where they mean it.
REQUIRE_PERSISTENT_STORES = False
APPLICATION_ENVIRONMENT = "test"
# The suite never contacts koda.ee; a test that needs a title patches the fetch.
PUBLICATION_TITLE_FETCH = False
KODA_NEWS_CHECK = False
REGISTER_WATCH_FETCH = False
REGISTER_WATCH_AI = False
REGISTER_SWEEP = False
REGISTER_SWEEP_AI = False
# The suite never contacts the ECB; a test passes a fake fetch (app/ai_usage/ecb.py).
AI_FX_FETCH = False

# No `collectstatic` has run for a test process, so the hashed manifest the
# production backend expects does not exist.
STATIC_MANIFEST = False

# In-process cache. The deployed settings use a database cache so that the PIN
# lockout counter is shared between gunicorn workers; a test process has one
# worker, so the reason does not apply, and this avoids needing
# `createcachetable` before the suite can run.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Evidence and derivatives written by tests go to throwaway directories, never
# the checkout — and to *separate* ones, because keeping the two storage classes
# apart is itself a property under test (docs/adr/0014).
#
# A fresh directory per process, which is worth knowing about: anything that
# shells out to `manage.py` from inside the suite must pass
# DJANGO_SETTINGS_MODULE=config.settings explicitly, or the child gets its own
# empty evidence directory and every file it looks for is missing. The browser
# suite learned this the hard way.
#
# These are the floor rather than what a test normally writes to: the autouse
# `evidence_root` fixture in tests/conftest.py gives every test its own
# directory on top of this. Both layers exist on purpose — the fixture is what
# isolates one test from another, and these are what a process gets before any
# fixture has run, and what a settings module that is *not* this one would not
# have.
EVIDENCE_ROOT = Path(tempfile.mkdtemp(prefix="juristid-evidence-"))
DERIVATIVE_ROOT = Path(tempfile.mkdtemp(prefix="juristid-derivatives-"))
LEGACY_SOURCE_ROOT = Path(tempfile.mkdtemp(prefix="juristid-legacy-source-"))
PENDING_UPLOAD_ROOT = Path(tempfile.mkdtemp(prefix="juristid-pending-uploads-"))

# And having chosen them, prove they are not a deployment's. The lines above are
# unconditional today, so this can only fire if someone edits them — which is
# the point: the cost of getting this wrong is measured in files written to the
# Chamber's evidence store, and a comment saying "keep these temporary" is not a
# control.
assert_storage_is_isolated(
    {
        "EVIDENCE_ROOT": EVIDENCE_ROOT,
        "DERIVATIVE_ROOT": DERIVATIVE_ROOT,
        "LEGACY_SOURCE_ROOT": LEGACY_SOURCE_ROOT,
        "PENDING_UPLOAD_ROOT": PENDING_UPLOAD_ROOT,
    }
)

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    EVIDENCE_STORAGE_ALIAS: {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(EVIDENCE_ROOT)},
    },
    DERIVATIVE_STORAGE_ALIAS: {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(DERIVATIVE_ROOT)},
    },
    LEGACY_SOURCE_STORAGE_ALIAS: {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(LEGACY_SOURCE_ROOT)},
    },
    PENDING_UPLOAD_STORAGE_ALIAS: {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(PENDING_UPLOAD_ROOT)},
    },
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# Personal passwords hash with Argon2id in the suite too — the algorithm under
# test is the one that ships — but at a cost a test can afford: the suite sets
# hundreds of passwords, and the deployed parameters are measured in tens of
# megabytes each. `juristid.E031` refuses parameters like these on a real-data
# deployment, and tests/test_local_auth_passwords.py asserts the shipped defaults.
# Reset mail inline, so a test asserts the outbox where the request returns;
# tests/test_local_auth_lifecycle.py exercises the background path on its own.
ACCOUNT_EMAIL_IN_BACKGROUND = False
AI_HELPERS_IN_BACKGROUND = False
STATS_CHAT_IN_BACKGROUND = False
LOCAL_AUTH_ARGON2_TIME_COST = 1
LOCAL_AUTH_ARGON2_MEMORY_KIB = 1024
LOCAL_AUTH_ARGON2_PARALLELISM = 1
